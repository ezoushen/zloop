#!/usr/bin/env python3
"""The local board's scheduling rules and its command line."""
import os
import select
import json
import re
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing, contextmanager
import unittest
from pathlib import Path
from unittest.mock import patch

import support
import front_matter
import run_criteria

os.environ.pop("TICKET_PRIORITY", None)
os.environ.pop("MAX_LIVE", None)

SCRIPT = support.script("next_tickets.py")
nt = support.load_script("next_tickets.py", "next_tickets")
ready, can_verify, counts, report_problems, MAX_LIVE = (
    nt.ungated_ready, nt.can_verify, nt.counts, nt.report_problems, nt.MAX_LIVE)


def ticket(name, status, touches, devices=(), blocked=()):
    return {"ticket": name, "status": status, "touches": list(touches), "devices": list(devices),
            "blocked_by": list(blocked), "model": "sonnet", "path": "x"}


def names(tickets):
    return [fm["ticket"] for fm in ready(tickets)]


class Scheduling(unittest.TestCase):
    def test_review_selection_continues_without_a_user_pin(self):
        with patch('agent_models.ask_route') as ask:
            ask.return_value = {'status': 'selection_required', 'result': {'eligible_candidates': ['a', 'b']}}
            message, = nt.rerouted('codex', Path('reports'))
            self.assertIn('--assignment', message)
            self.assertIn('--selection', message)
            self.assertNotIn('--candidate', message)
            ask.return_value = {'status': 'no_route'}
            self.assertEqual(nt.rerouted('codex', Path('reports')), [])


    def test_a_device_is_held_only_while_its_holder_is_verifying(self):
        # An unrelated ticket may start work on a device it will not touch until its own E2E run...
        verifying_on_ios = {
            "apple-native-edge/01": ticket("apple-native-edge/01", "verifying", ["apple"], ["ios"]),
            "runtime-instance/02": ticket("runtime-instance/02", "ready", ["runtime"], ["android", "ios"]),
        }
        assert names(verifying_on_ios) == ["runtime-instance/02"], names(verifying_on_ios)
        # ...but it must not enter `verifying` while the holder is still there.
        assert can_verify(verifying_on_ios, "runtime-instance/02") is False
        verifying_on_ios["apple-native-edge/01"]["status"] = "done"
        assert can_verify(verifying_on_ios, "runtime-instance/02") is True

    def test_two_live_tickets_never_share_an_area(self):
        same_area = {"a/01": ticket("a/01", "implementing", ["runtime"]),
                     "b/01": ticket("b/01", "ready", ["runtime"])}
        assert names(same_area) == [], names(same_area)

    def test_blockers_must_be_done_and_the_live_cap_holds(self):
        blocked = {"a/01": ticket("a/01", "reviewing", ["apple"]),
                   "b/01": ticket("b/01", "ready", ["runtime"], blocked=["a/01"])}
        assert names(blocked) == [], names(blocked)
        assert len(ready({f"s{i}/01": ticket(f"s{i}/01", "ready", [f"area{i}"]) for i in range(MAX_LIVE + 2)})) == MAX_LIVE

    def test_tickets_of_one_spec_run_together_when_their_areas_differ(self):
        same_spec_parallel = {"s/01": ticket("s/01", "implementing", ["generator"]),
                              "s/02": ticket("s/02", "ready", ["docs"]),
                              "t/01": ticket("t/01", "ready", ["apple"])}
        assert names(same_spec_parallel) == ["s/02", "t/01"], names(same_spec_parallel)

    def test_a_full_board_admits_nothing(self):
        # The live cap is checked before admitting a candidate, not after.
        full = {f"s{i}/01": ticket(f"s{i}/01", "implementing", [f"area{i}"]) for i in range(MAX_LIVE)}
        full["spare/01"] = ticket("spare/01", "ready", ["spare"])
        assert names(full) == [], names(full)

    def test_a_spec_verifies_with_every_device_its_tickets_name(self):
        spec_union = {"u/01": ticket("u/01", "done", ["a"], ["android"]),
                      "u/02": ticket("u/02", "verifying", ["b"], []),
                      "v/01": ticket("v/01", "done", ["c"], ["android"])}
        assert can_verify(spec_union, "v/01") is False

    def test_the_count_line_names_every_bucket(self):
        # Zeros included, so the goal evaluator can read "0 ready".
        line = counts({"a/01": ticket("a/01", "done", ["x"])})
        assert line == "1 done · 0 blocked · 0 ready · 0 live", line

    def test_a_recorded_branch_name_follows_git_rules_and_is_never_head_or_an_option(self):
        for name in ('-h', 'HEAD', 'feat/\x00bad', 'main~1', '', None):
            assert not nt.valid_branch_name(name), name
        for name in ('main', 'feat/x-01', 'feat/x+01', '_workstream', 'feat/v1.2'):
            assert nt.valid_branch_name(name), name

    def test_acceptance_requires_base_section_and_checkboxes(self):
        good = "base: `" + "a" * 40 + "`\n## Implemented\n- [x] done\n"
        assert report_problems(good) == [], report_problems(good)
        assert len(report_problems("# empty\n")) == 3


class BoardProblems(unittest.TestCase):
    """The reader and the check name each problem's workstreams, so no caller reads them out of its text."""

    def board(self, folder='repo', **files):
        """A board under a checkout named `folder`, each file (`slug/NN-x.md`) holding its front matter."""
        root = Path(tempfile.mkdtemp()) / folder
        self.addCleanup(shutil.rmtree, root.parent, True)
        for name, text in files.items():
            path = root / '.scratch' / name.replace('__', '/')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        patcher = patch.multiple(nt, ROOT=root, ISSUES=root / '.scratch')
        patcher.start()
        self.addCleanup(patcher.stop)
        return root / '.scratch'

    @staticmethod
    def text(name, blocked='', status='ready'):
        return f'---\nticket: {name}\nstatus: {status}\nblocked_by: [{blocked}]\ntouches: []\ndevices: []\n---\n'

    def test_a_refused_file_is_returned_with_the_workstream_of_its_folder_and_the_rest_is_still_read(self):
        scratch = self.board('a: copy', **{'demo__issues__01-a.md': self.text('demo/01'),
                                           'other__issues__01-a.md': self.text('other/one')})
        tickets, refused = nt.load()
        self.assertEqual(sorted(tickets), ['demo/01'])
        self.assertEqual([(problem.text, problem.slugs) for problem in refused],
                         [(f"{scratch / 'other' / 'issues' / '01-a.md'}: invalid ticket id 'other/one'", ('other',))])

    def test_an_unreadable_file_is_refused_as_its_workstreams(self):
        scratch = self.board(**{'demo__issues__01-a.md': self.text('demo/01')})
        (scratch / 'demo' / 'issues' / '02-b.md').write_bytes(b'\xff\xfe---\n')
        _, refused = nt.load()
        self.assertEqual([(problem.text.split(': cannot be read')[0], problem.slugs) for problem in refused],
                         [(str(scratch / 'demo' / 'issues' / '02-b.md'), ('demo',))])

    def test_a_ticket_problem_bears_on_its_workstream_and_a_cycle_on_each_workstream_it_lists(self):
        self.board(**{'a__issues__01-a.md': self.text('a/01', 'b/01'), 'b__issues__01-b.md': self.text('b/01', 'a/01'),
                      'c__issues__01-c.md': self.text('c/01', status='odd'),
                      'd__issues__01-d.md': self.text('d/01', 'd/02'), 'd__issues__02-d.md': self.text('d/02', 'd/01')})
        tickets, refused = nt.load()
        found = {problem.text: problem.slugs for problem in nt.problems(tickets, refused)}
        self.assertEqual(found["c/01: status 'odd' is not one of ['blocked', 'done', 'fixing', 'implementing', "
                               "'ready', 'reviewing', 'verifying']"], ('c',))
        cycles = {text.split(': ')[0]: slugs for text, slugs in found.items()}
        self.assertEqual(sorted(cycles['workstream dependency cycle']), ['a', 'b'])
        ticket_cycles = [slugs for text, slugs in found.items() if text.startswith('ticket dependency cycle')]
        self.assertEqual(sorted(sorted(set(slugs)) for slugs in ticket_cycles), [['a', 'b'], ['d']])

    def test_a_blocker_in_a_workstream_with_a_refused_file_is_not_called_missing(self):
        # Rule: the board cannot tell whether the refused file held the blocker (the ticket its number or its text
        # names); a blocker no refused file could hold is still missing.
        self.board(**{'demo__issues__01-a.md': self.text('demo/01', 'other/01, other/one, other/99'),
                      'other__issues__01-a.md': self.text('other/one')})
        tickets, refused = nt.load()
        self.assertEqual([problem.text for problem in nt.problems(tickets, refused) if 'does not exist' in problem.text],
                         ['demo/01: blocked_by other/99 does not exist'])

    def test_the_problems_of_a_workstream_are_those_that_list_it(self):
        found = [nt.Problem('x', ('a',)), nt.Problem('y', ('b', 'a')), nt.Problem('z', ('b',))]
        self.assertEqual(nt.bearing(found, 'a'), ['x', 'y'])


class PerformanceContract(unittest.TestCase):
    def test_fresh_branch_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def git(*args):
                subprocess.run(['git', '-C', tmp, '-c', 'user.name=t', '-c', 'user.email=t@t', *args], check=True)

            git('init', '-q', '-b', 'main')
            git('commit', '-q', '--allow-empty', '-m', 'start')
            git('branch', 'feat/name')
            git('pack-refs', '--all')
            support.ticket_file(root, 'demo/01')
            board = support.load_script('next_tickets.py')
            def read(*args):
                return [board.branch_ref(name) for name in ('main', 'feat/name', 'HEAD', '-x', 'main~1', None)]

            for expected in ('refs/heads/feat/name', None):
                observed = []
                with patch.object(board, 'ready', side_effect=read), patch('builtins.print', side_effect=observed.append), \
                        patch.object(subprocess, 'run', wraps=subprocess.run) as calls:
                    board.main(['--repo', str(root)])
                self.assertEqual(json.loads(observed[-1]), ['refs/heads/main', expected, None, None, None, None])
                commands = [call.args[0] for call in calls.call_args_list]
                self.assertEqual(sum('for-each-ref' in cmd for cmd in commands), 1)
                self.assertEqual(sum('rev-parse' in cmd for cmd in commands), 1)
                self.assertFalse(any('show-ref' in cmd or 'check-ref-format' in cmd for cmd in commands))
                if expected:
                    git('branch', '-D', 'feat/name')

    def test_hot_board_commands_spend_a_fixed_git_budget_whatever_the_ticket_count(self):
        # Rule: the board, its check and the delivery reader the stop hold runs read git a fixed number of times, so a
        # board of 12 tickets costs what one of 3 does. Ready and check: the checkout's layout. Delivery of a live
        # branch: the layout, one branch listing that carries each branch's commit, and the merge base of the reviewed
        # range. Delivery of a finished workstream whose heads only the remote's main holds: the layout, the listing
        # and one containment query for each recorded head, never one for each main, and the merge base.
        budget = {'ready': 1, 'check': 1, 'live delivery': 3, 'finished delivery': 5}
        spent = {}
        for count in (3, 12):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)

                def git(*args):
                    return subprocess.run(['git', '-C', tmp, '-c', 'user.name=t', '-c', 'user.email=t@t', *args],
                                          check=True, capture_output=True, text=True).stdout.strip()

                git('init', '-q', '-b', 'main')
                git('commit', '-q', '--allow-empty', '-m', 'start')
                start = git('rev-parse', 'HEAD')
                git('switch', '-q', '-c', 'feat/fx')
                git('commit', '-q', '--allow-empty', '-m', 'work')
                head = git('rev-parse', 'HEAD')
                git('switch', '-q', 'main')
                for number in range(1, count + 1):
                    support.ticket_file(root, f'fx/{number:02d}', 'done')
                report = root / '.scratch/fx/reports/spec-review.md'
                report.parent.mkdir(parents=True)
                report.write_text(f'---\nreview_status: clean\ndocumentation_status: passed\ne2e_status: passed\n'
                                  f'review_head: {head}\ne2e_head: {head}\nreview_base: {start}\n'
                                  f'review_diff_base: {start}\nreview_by: review/fx/1\ne2e_by: e2e/fx/1\n---\n')
                board = support.load_script('next_tickets.py', f'next_tickets_budget_{count}')

                def calls(*args, refused=False):
                    """The git calls of one command; `refused` when it must exit naming its workstream's problems
                    (this fixture collects no worker attempts), else it must finish."""
                    with patch.object(subprocess, 'run', wraps=subprocess.run) as run, patch('builtins.print'):
                        if refused:
                            with self.assertRaises(SystemExit) as exited:
                                board.main(['--repo', str(root), *args])
                            self.assertRegex(str(exited.exception.code), '^fx: review_by: ')
                        else:
                            board.main(['--repo', str(root), *args])
                    return sum(call.args[0][0] == 'git' for call in run.call_args_list)

                spent[count] = {'ready': calls(), 'check': calls('--check'),
                                'live delivery': calls('fx', '--delivery', refused=True)}
                git('update-ref', 'refs/remotes/origin/main', head)
                git('branch', '-D', 'feat/fx')
                spent[count]['finished delivery'] = calls('fx', '--delivery', refused=True)
        self.assertEqual(spent, {3: budget, 12: budget})


BY_HAND = (0, 1, 'clean', {'planned': 'F-1'}), (1, 2, 'clean')  # A planned finding no review lists.
CLOSED = {'rows': [('F-1', 'fixed')]}  # A pass whose report settles the finding an earlier one confirmed.


FINDING = {'axis': 'spec', 'scope': 'new here', 'priority': 'P1', 'trace': 'never closed', 'class': 'leak', 'search': 'x',
           'cause': 'unknown', 'anchor': {'file': 'code.py', 'line': 1, 'text': 'open(path)'}, 'instances': []}


class BoardCLI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='zloop-board-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        subprocess.run(['git', 'init', '-q', '-b', 'main', str(self.root)], check=True)

    def write_ticket(self, name, status='ready', touches='runtime', blocked='', devices='', extra='', accepted=True, skills=()):
        """A ticket file; a done one carries the acceptance fields `--accept` writes, unless `accepted` is False."""
        # inline/01 of a measured workstream keeps the start measured_ticket recorded, as --set would have.
        if name == 'inline/01' and getattr(self, 'inline_start', None) and 'start:' not in extra:
            extra += f'start: {self.inline_start}\n'
        return support.ticket_file(self.root, name, status, blocked_by=blocked, touches=touches, devices=devices, extra=extra, skills=skills,
                                   accepted=accepted and 'accepted:' not in extra and 'delivered_by' not in extra)

    def refresh_research(self, slug):
        root = self.root/'.scratch'/slug
        support.research_fixture(root, [front_matter.parse(p.read_text())['ticket']
                                       for p in (root/'issues').glob('*.md')])

    def cli(self, *args, code=0, input=None, research=True):
        if research and args and not args[0].startswith('-') and (
                '--new' in args or '--accept' in args or '--set' in args or len(args) == 1):
            root = self.root/'.scratch'/args[0]
            names = [fm['ticket'] for p in (root/'issues').glob('*.md') if (fm := front_matter.parse(p.read_text())) and fm.get('ticket')]
            if '--new' in args:
                names.append(args[0]+'/%02d' % (max([0]+[int(n[-2:]) for n in names])+1))
            if not (root/'alignment.md').exists() or '--new' in args:
                support.research_fixture(root, names)
        result = support.run_cli(SCRIPT, '--repo', str(self.root), *args, input=input)
        assert result.returncode == code, result.stdout + result.stderr
        return result

    def orchestrate(self, *flags, **env):
        """Bind a session through the board in this process, as `--orchestrate` does from the host's shell."""
        hosts = support.worker_lifecycle.SESSION_VARIABLES
        with patch.dict(os.environ, {**dict.fromkeys(hosts, ""), **env}):
            support.load_script("next_tickets.py", "next_tickets_bind").main(
                ["--repo", str(self.root), "fx", "--orchestrate", *flags])

    def test_new_writes_the_next_numbered_ticket_from_the_template(self):
        # A ticket file is one command, with the template's front matter and body (skills/refine/ticket-template.md)
        # and the board's next number.
        self.write_ticket('fx/07')
        first = self.cli('fx', '--new', 'Proxy on every node').stdout.strip()
        self.assertEqual(first, str(self.root.resolve() / '.scratch/fx/issues/08-proxy-on-every-node.md'))
        second = self.cli('fx', '--new', 'WARP: root cause', '--blocked-by', 'fx/08', '--touches', 'k8s',
                          '--touches', 'docs').stdout.strip()
        self.assertEqual(second, str(self.root.resolve() / '.scratch/fx/issues/09-warp-root-cause.md'))
        text = Path(second).read_text()
        self.assertTrue(text.startswith('---\nticket: fx/09\nstatus: ready\nblocked_by: [fx/08]\ntouches: [k8s, docs]\n'
                                        'devices: []\nneeds: []\nskills: []\nmodel: standard\nworker:\n---\n# 09: WARP: root cause\n'), text)
        self.assertIn('\n**Story:** As a <actor>', text)
        self.assertIn('\n## Acceptance criteria\n', text)
        self.cli('fx', '--check')
        # A new workstream starts at 01.
        self.assertEqual(Path(self.cli('new-run', '--new', 'First').stdout.strip()).name, '01-first.md')
        # A title naming `<slug>` keeps it; only the template's own placeholder is filled.
        third = Path(self.cli('fx', '--new', 'Rename <slug> in the CLI').stdout.strip())
        self.assertIn('\n# 10: Rename <slug> in the CLI\n', third.read_text())
        before = sorted(self.root.glob('.scratch/*/issues/*.md'))
        for args in (('--new', 'No slug'), ('fx', '--new', '  '), ('fx', '--new', 'two\nlines'),
                     ('fx', '--new', 'two\u2028lines'), ('fx', '--new', 'Gated', '--blocked-by', 'fx/99'),
                     ('fx', '--new', 'Areas', '--touches', 'a,b')):
            with self.subTest(args=args):
                self.cli(*args, code=2)
        self.assertEqual(sorted(self.root.glob('.scratch/*/issues/*.md')), before)

    def test_new_refuses_a_title_that_breaks_the_summary_line_convention(self):
        # Rule (standards/titles.md): a ticket title is at most 50 characters, has no full stop and does
        # not start with an article. Each refusal writes nothing, names the broken rule and the standard.
        before = sorted(self.root.glob('.scratch/*/issues/*.md'))
        fifty, fifty_one = 'Show every running worker as running in the boards', 'Show every running worker as running in the sidebar'
        self.assertEqual((len(fifty), len(fifty_one)), (50, 51))
        for title, rule in (('A running worker reads as running', 'starts with an article'),
                            ('The running worker reads as running', 'starts with an article'),
                            ('an idle worker reads as idle', 'starts with an article'),
                            (fifty_one, 'is 51 characters; keep it at most 50'),
                            ('Show a running worker as running.', 'ends with a full stop'),
                            ('修正拼字錯誤', 'has no English word; write it in English')):
            with self.subTest(title=title):
                refused = self.cli('fx', '--new', title, code=2)
                self.assertIn(f'--new wrote nothing: the title {rule}', refused.stderr)
                self.assertIn("git's summary-line convention", refused.stderr)
        # Every broken rule is named at once, so fixing one does not uncover the next.
        refused = self.cli('fx', '--new', 'The quick brown fox jumps over the lazy dog again and again.', code=2)
        for rule in ('is 60 characters; keep it at most 50', 'ends with a full stop', 'starts with an article'):
            self.assertIn(f'--new wrote nothing: the title {rule}', refused.stderr)
        self.assertEqual(sorted(self.root.glob('.scratch/*/issues/*.md')), before)
        for title in ('Show a running worker as running', fifty, 'Another worker reads as idle', 'Theme the board'):
            with self.subTest(title=title):
                self.assertTrue(Path(self.cli('fx', '--new', title).stdout.strip()).is_file())

    def test_new_refuses_a_title_another_ticket_of_the_workstream_has(self):
        # A ticket's branch and worktree are named after its title, so two tickets with one title would share them.
        self.cli('fx', '--new', 'Fix the typo')
        before = sorted(self.root.glob('.scratch/*/issues/*.md'))
        refused = self.cli('fx', '--new', 'Fix the typo!', code=2)
        self.assertIn('--new wrote nothing: ticket fx/01 already has the title words fix-the-typo, which name its branch '
                      'fx/fix-the-typo; reword the title', refused.stderr)
        self.assertEqual(sorted(self.root.glob('.scratch/*/issues/*.md')), before)
        self.assertTrue(Path(self.cli('other', '--new', 'Fix the typo').stdout.strip()).is_file())

    def test_lint_reports_unobservable_or_always_passing_verify(self):
        # Rule: a criterion needs a known observer (code, agent, user), and a code Verify command must be able to
        # signal failure. Valid tickets exit 0, findings exit 1, invalid invocation exit 2; --check keeps its contract.
        def criterion(*lines):
            return '- [ ] Given a, when b, then c.\n' + ''.join(f'      {line}\n' for line in lines)

        def ticket(slug, *items):
            path = self.write_ticket(f'{slug}/01')
            path.write_text(path.read_text() + '## Acceptance criteria\n\n' + '\n'.join(items))

        ran = self.root / 'ran'
        ticket('good', criterion('Verify (code): `.venv/bin/python tests/run_clean.py tests/test_x.py` covers it.'),
               criterion('Verify (code): `test -f a && grep -q b a` finds it.'),
               criterion('Verify (code): `make check || exit 1` runs it.'),
               criterion('Verify (code): covers it in prose, with no command to read.'),
               criterion('Verify (code): `false || true && false` ends on a required command.'),
               criterion('Verify (code): `false || true && false;` remains fallible.'),
               criterion('Verify (code): `false || true;;` is outside the supported syntax.'),
               criterion("Verify (code): `grep -q ';' true` may find no match."),
               criterion('Verify (code): `false # || true;` can fail before the comment.'),
               criterion('Verify (code): `false || exit 1; true` exits before the final success.'),
               criterion('Verify (code): `set -e; false; echo ok` stops at the first failure.'),
               criterion("Verify (code): `printf '%d' nope` fails on its bad number."),
               criterion('Verify (code): true to the spec; the report shows it | the panel reads it.'),
               criterion('Verify (agent): a reviewer reads the report.'),
               criterion('Verify (user): the operator sees the panel.'))
        bad = {
            'no-observer': ([criterion('The panel shows it.')],
                            'criterion 1: no `Verify (code|agent|user):` line'),
            'unknown-observer': ([criterion('Verify (robot): checks it.')],
                                 "criterion 1: unknown observer 'robot'; use one of code, agent, user"),
            'always-true': ([criterion('Verify (code): `true` passes.')], 'criterion 1: `true` cannot signal failure'),
            'echo-only': ([criterion('Verify (code): `echo ok` passes.')], 'criterion 1: `echo ok` cannot signal failure'),
            'or-true': ([criterion(f'Verify (code): `touch {ran}; make check || true` runs it.')],
                        f'criterion 1: `touch {ran}; make check || true` masks failure with `|| true`'),
            'or-colon': ([criterion('Verify (code): `make check || :` runs it.')],
                         'criterion 1: `make check || :` masks failure with `|| :`'),
            'or-exit-zero': ([criterion('Verify (code): `make check || exit 0` runs it.')],
                             'criterion 1: `make check || exit 0` masks failure with `|| exit 0`'),
            'semicolon-exit': ([criterion('Verify (code): `make check; exit 0` runs it.')],
                               'criterion 1: `make check; exit 0` masks failure with `; exit 0`'),
            'conditional-then-exit': ([criterion('Verify (code): `false && true; exit 0` runs it.')],
                                      'criterion 1: `false && true; exit 0` masks failure with `; exit 0`'),
            'conditional-then-fallback': ([criterion('Verify (code): `false && true || true` runs it.')],
                                          'criterion 1: `false && true || true` masks failure with `|| true`'),
            'terminated-exit': ([criterion('Verify (code): `false && true; exit 0;` runs it.')],
                                'criterion 1: `false && true; exit 0;` masks failure with `; exit 0`'),
            'terminated-fallback': ([criterion('Verify (code): `false || true;` runs it.')],
                                    'criterion 1: `false || true;` masks failure with `|| true`'),
            'literal-hash': ([criterion('Verify (code): `test -f tests/test_a#1.py || true;` runs it.')],
                             'criterion 1: `test -f tests/test_a#1.py || true;` masks failure with `|| true`'),
            'blank-code': ([criterion('Verify (agent): Observe the result.'), criterion('Verify (code):   \t')],
                           'criterion 2: blank Verify (code)'),
            'bare-true': ([criterion('Verify (code): true')], 'criterion 1: `true` cannot signal failure'),
            'bare-fallback': ([criterion('Verify (code): false || true')],
                              'criterion 1: `false || true` masks failure with `|| true`'),
            'second-bad': ([criterion('Verify (code): `make check` runs it.'), criterion('Verify (agent): reads it.'),
                            criterion('Verify (code): `pytest | true` runs it.')],
                           'criterion 3: `pytest | true` masks failure with `| true`'),
        }
        for slug, (items, _) in bad.items():
            ticket(slug, *items)
        self.assertEqual(self.cli('good', '--lint').stdout, '')
        for slug, (_, finding) in bad.items():
            with self.subTest(slug=slug):
                self.assertEqual(self.cli(slug, '--lint', code=1).stdout, f'{slug}/01: {finding}\n')
        self.assertFalse(ran.exists(), 'lint ran a ticket command')
        self.assertEqual(self.cli('--lint', code=1).stdout.count('\n'), len(bad))
        for args in (('good', '--lint', '--check'), ('good', '--lint', '--counts'), ('nope', '--lint')):
            with self.subTest(args=args):
                self.cli(*args, code=2)
        for slug in ('good', *bad):
            self.cli(slug, '--check')

    def test_a_ready_ticket_names_its_branch_and_worktree(self):
        # The names come from the ticket's file name, not its heading, so the host takes them from the board.
        made = Path(self.cli('fx', '--new', 'Format money').stdout.strip())
        made.write_text(made.read_text().replace('# 01: Format money', '# 01: money format'))
        ticket = json.loads(self.cli('fx').stdout)[0]
        self.assertEqual((ticket['branch'], ticket['worktree']), ('fx/format-money', '.worktrees/fx--format-money'))

    def test_new_keeps_an_apostrophe_inside_its_word_in_the_file_stem(self):
        # The stem is the ticket's branch name: "git's" is one word, not "git" and "s".
        made = Path(self.cli('fx', '--new', "Hold titles to git's summary-line convention").stdout.strip())
        self.assertEqual(made.name, '01-hold-titles-to-gits-summary-line-convention.md')
        made = Path(self.cli('fx', '--new', 'Don\u2019t split a curly one').stdout.strip())
        self.assertEqual(made.name, '02-dont-split-a-curly-one.md')
        # An accented letter keeps its base letter rather than dropping out of the branch name.
        made = Path(self.cli('fx', '--new', 'Fix r\u00e9sum\u00e9 parsing').stdout.strip())
        self.assertEqual(made.name, '03-fix-resume-parsing.md')

    def test_new_keeps_the_board_valid_under_parallel_calls_and_dependency_cycles(self):
        # Parallel calls each take their own number, and a dependency on another workstream that would close a cycle the
        # board's check refuses is refused.
        support.research_fixture(self.root/'.scratch/par', [f'par/{n:02}' for n in range(1,5)])
        calls = [subprocess.Popen([sys.executable, '-B', str(SCRIPT), '--repo', str(self.root), 'par', '--new',
                                   f'task {n}'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                 for n in range(4)]
        names = sorted(Path(call.communicate()[0].strip()).name[:3] for call in calls)
        self.assertEqual(names, ['01-', '02-', '03-', '04-'])
        self.cli('par', '--check')
        self.write_ticket('a/01')
        self.write_ticket('b/01', blocked='a/01')
        before = sorted(self.root.glob('.scratch/*/issues/*.md'))
        refused = self.cli('a', '--new', 'Add two', '--blocked-by', 'b/01', code=2)
        self.assertIn('workstream dependency cycle', refused.stderr)
        self.assertIn('--new wrote nothing: the board with this ticket fails its check', refused.stderr)
        self.assertEqual(sorted(self.root.glob('.scratch/*/issues/*.md')), before)
        # Two workstreams cutting tickets on each other at once close no cycle either.
        pairs = (('c', 'd'), ('e', 'f'), ('g', 'h'), ('i', 'j'))  # Four races at once, so a lost one shows.
        for slug in (slug for pair in pairs for slug in pair):
            self.write_ticket(f'{slug}/01')
            support.research_fixture(self.root/'.scratch'/slug, [f'{slug}/01', f'{slug}/02'])
        calls = [subprocess.Popen([sys.executable, '-B', str(SCRIPT), '--repo', str(self.root), mine, '--new', 'Cross',
                                   '--blocked-by', f'{theirs}/01'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                 for one, other in pairs for mine, theirs in ((one, other), (other, one))]
        for call in calls:
            call.communicate()
        self.assertEqual(sorted(call.returncode for call in calls), [0] * 4 + [2] * 4)
        self.cli('c', '--check')
        # A note beside the tickets, named by a date, is no ticket number.
        (self.root / '.scratch/a/issues/2026-11-06-handoff.md').write_text('# handoff\n')
        self.assertEqual(Path(self.cli('a', '--new', 'Add two').stdout.strip()).name, '02-add-two.md')
        # A note holding the next ticket's file name is named, not a traceback.
        (self.root / '.scratch/a/issues/03-add-three.md').write_text('# notes\n')
        refused = self.cli('a', '--new', 'Add three', code=2)
        self.assertIn('--new wrote nothing: ', refused.stderr)
        self.assertIn('03-add-three.md is taken by a file that is no ticket on the board', refused.stderr)

    def test_set_keeps_the_comment_lines_beside_the_fields_it_writes(self):
        # Replacing a block list must not take the comments and blank lines after a scalar field.
        path = self.write_ticket('fx/01', extra='worker:\n# decided with the user\n\n# areas locked below\n')
        self.cli('fx', '--set', 'fx/01', 'worker=inline')
        self.assertIn('\nworker: inline\n# decided with the user\n\n# areas locked below\n---\n', path.read_text())

    def test_a_done_ticket_with_no_acceptance_fails_the_boards_check_until_it_is_accepted(self):
        # A done ticket carries what only an acceptance writes: an accepted commit and report digest, or the merged PRs or
        # successful CI runs that accepted it.
        merged = 'https://github.com/o/configs/pull/1'
        path = self.write_ticket('fx/01', status='done', accepted=False)
        refusal = ('fx/01: status done with no acceptance; accept it with --accept fx/01, or --accept fx/01 --delivered-by '
                   '<url> for a merged PR or successful CI run')
        for args, code in ((('--check',), 1), (('--counts',), 1), ((), 1), (('--delivery',), 1), (('--new', 'Next'), 2)):
            with self.subTest(args=args):
                self.assertIn(refusal, self.cli('fx', *args, code=code).stderr)
        for extra, ok in ((f"accepted: {'a' * 40}\n", False), (f"accepted: abc\naccepted_report: {'b' * 64}\n", False),
                          (f"accepted: {'a' * 40}\naccepted_report: b\n", False),
                          (f"accepted: {'a' * 40}\naccepted_report: {'b' * 64}\n", True),
                          ('delivered_by: [12]\n', False), ('delivered_by: []\n', False),
                          (f'delivered_by: [{merged}, 12]\n', False), (f'delivered_by: [{merged}]\n', True),
                          ('delivered_by: [https://github.com/o/r/actions/runs/7]\n', True),
                          ('delivered_by: [https://github.com/o/r/actions/runs/7/job/8]\n', False),
                          (f'delivered_by: {merged}\n', True)):
            with self.subTest(extra=extra):
                self.write_ticket('fx/01', status='done', extra=extra)
                self.cli('fx', '--check', code=0 if ok else 1)
        # `--set` with `--counts` counts only a board that passes the check.
        self.write_ticket('fx/01', status='done', accepted=False, extra='worker:\n')
        self.refresh_research('fx')
        refused = self.cli('fx', '--set', 'fx/01', 'worker=inline', '--counts', code=1).stderr
        self.assertIn(refusal, refused)
        # The set is written before the check refuses the count, and the refusal says so.
        self.assertIn('fx/01: set as asked; no counts while the board fails its check', refused)
        self.assertIn('worker: inline', path.read_text())
        # The step the refusal names works on that ticket, even while another such ticket waits its turn:
        # plain --accept runs and judges the branch evidence, which here is missing.
        self.write_ticket('fx/02', status='done', accepted=False)
        tried = self.cli('fx', '--accept', 'fx/02', code=1).stderr
        self.assertIn('fx/02: no report at', tried)
        self.assertNotIn('status done with no acceptance', tried)
        self.write_ticket('fx/02', status='done', accepted=False)
        with self.gh({merged: ('MERGED', 'c' * 40)}):
            self.refresh_research('fx')
            self.cli('fx', '--accept', 'fx/01', '--delivered-by', merged)
            self.assertEqual(front_matter.parse(path.read_text())['delivered_by'], [merged])
            self.cli('fx', '--accept', 'fx/02', '--delivered-by', merged)
        self.cli('fx', '--check')

    def test_a_done_ticket_whose_acceptance_fails_again_leaves_done(self):
        # Re-running --accept on a done ticket whose report is gone withdraws its acceptance and blocks it, with why, rather
        # than leave it done, a state the board's check refuses.
        self.write_ticket('fx/01', status='done')
        self.cli('fx', '--accept', 'fx/01', code=1)
        fm = front_matter.parse(next(self.root.glob('.scratch/fx/issues/01-*.md')).read_text())
        self.assertEqual((fm['status'], fm.get('accepted'), fm.get('accepted_report')), ('blocked', None, None))
        self.assertEqual(fm['blocker'], 'its acceptance failed again; restore the evidence, then --accept it')
        self.cli('fx', '--check')
        lent = self.write_ticket('fx/03', status='done', devices='ios')
        self.refresh_research('fx')
        self.cli('fx', '--set', 'fx/03', 'status=verifying')
        self.cli('fx', '--accept', 'fx/03', code=1)
        fm = front_matter.parse(lent.read_text())
        self.assertEqual((fm['status'], fm.get('accepted')), ('verifying', None))
        self.cli('fx', '--set', 'fx/03', 'status=done', code=1)
        self.cli('fx', '--check')
        # A ticket its merged PRs accept stays done whatever a branch acceptance finds.
        merged = self.write_ticket('fx/02', status='done', extra='delivered_by: [https://github.com/o/r/pull/1]\n')
        self.cli('fx', '--accept', 'fx/02', code=1)
        self.assertEqual(front_matter.parse(merged.read_text())['status'], 'done')

    def test_done_needs_the_report_digest_its_acceptance_recorded(self):
        # A missing report never matches a missing digest: done needs the report digest its acceptance recorded.
        self.commit('base')
        self.git('switch', '-q', '-c', 'feat/inline')
        work = self.commit('ticket work')
        self.write_ticket('inline/01', 'implementing', extra=f'accepted: {work}\n')
        self.assertIn('inline/01: status=done needs a passing --accept first',
                      self.cli('inline', '--set', 'inline/01', 'status=done', code=1).stderr)

    def gh(self, pulls, runs=None):
        """A `gh` on PATH answering `gh pr view <url> --json state,mergeCommit` from `pulls` (url to state, merge commit)
        and `gh run view <id> -R <host>/<owner>/<repo> --json status,conclusion` from `runs` (run URL to status,
        conclusion, then an exit status when it is not 0, or None for a reply that names neither); any other URL is
        one gh cannot read."""
        bin_dir = self.root / 'bin'
        bin_dir.mkdir(exist_ok=True)
        (bin_dir / 'pulls.json').write_text(json.dumps(pulls))
        (bin_dir / 'runs.json').write_text(json.dumps(runs or {}))
        stub = bin_dir / 'gh'
        stub.write_text(f'#!{sys.executable}\nimport json, sys\npulls = json.load(open({str(bin_dir / "pulls.json")!r}))\n'
                        f'runs = json.load(open({str(bin_dir / "runs.json")!r}))\n'
                        'args = sys.argv[1:]\n'
                        'if args[:2] == ["run", "view"] and args[3:4] == ["-R"] and args[5:] == ["--json", "status,conclusion"]:\n'
                        '    url = f"https://{args[4]}/actions/runs/{args[2]}"\n'
                        '    if url not in runs:\n'
                        '        sys.exit("failed to get run: HTTP 404: Not Found")\n'
                        '    print(json.dumps(dict(zip(("status", "conclusion"), runs[url] or ()))))\n'
                        '    sys.exit(len(runs[url] or ()) > 2 and runs[url][2])\n'
                        '    sys.exit()\n'
                        'if args[:2] != ["pr", "view"] or args[2] not in pulls:\n'
                        '    sys.exit(f"GraphQL: Could not resolve to a PullRequest ({args[2:3]})")\n'
                        'state, oid = pulls[args[2]]\n'
                        'print(json.dumps({"state": state, "mergeCommit": {"oid": oid} if oid else None}))\n')
        stub.chmod(0o755)
        return patch.dict(os.environ, {'PATH': f"{bin_dir}{os.pathsep}{os.environ['PATH']}"})

    def test_a_ticket_delivered_by_merged_prs_is_accepted_by_them_and_done_only_while_gh_says_merged(self):
        # PRs merged in other repositories, which the branch check cannot see, accept a ticket only as gh reports each
        # merged, never on an agent's word.
        one, two, three, four, five = (f'https://github.com/o/configs/pull/{n}' for n in (1, 2, 3, 4, 5))
        merged = {one: ('MERGED', 'a' * 40), two: ('OPEN', None), three: ('OPEN', None), four: ('CLOSED', None),
                  five: ('MERGED', None)}
        path = self.write_ticket('fx/01', status='implementing', extra='worker: inline\n')
        with self.gh(merged):
            refused = self.cli('fx', '--accept', 'fx/01', '--delivered-by', one, '--delivered-by', two, code=1)
            self.assertIn(f'fx/01: {two} is OPEN, not merged', refused.stderr)
            refused = self.cli('fx', '--accept', 'fx/01', '--delivered-by', 'https://github.com/o/configs/pull/9', code=1)
            self.assertIn('fx/01: gh cannot read https://github.com/o/configs/pull/9', refused.stderr)
            for url, problem in ((four, 'is CLOSED, not merged'), (five, 'names no merge commit')):
                with self.subTest(url=url):
                    refused = self.cli('fx', '--accept', 'fx/01', '--delivered-by', url, code=1)
                    self.assertIn(f'fx/01: {url} {problem}', refused.stderr)
            # Only a PR's own URL is evidence; a number, a flag or a second line is not.
            for value in ('12', '--repo=cli/cli', f'{one}\nstatus: done'):
                with self.subTest(value=value):
                    self.cli('fx', '--accept', 'fx/01', f'--delivered-by={value}', code=2)
            self.assertNotIn('delivered_by', path.read_text())
            self.assertIn('needs a passing --accept', self.cli('fx', '--set', 'fx/01', 'status=done', code=1).stderr)
        merged[two] = ('MERGED', 'b' * 40)
        with self.gh(merged):
            self.cli('fx', '--accept', 'fx/01', '--delivered-by', one, '--delivered-by', two)
            self.assertEqual(front_matter.parse(path.read_text())['delivered_by'], [one, two])
            self.cli('fx', '--set', 'fx/01', 'status=done')
            self.assertEqual(front_matter.parse(path.read_text())['status'], 'done')
            # A hand-written value that is no PR's URL never reaches gh.
            odd = self.write_ticket('fx/04', status='implementing', extra='worker: inline\ndelivered_by: [12]\n')
            self.refresh_research('fx')
            self.assertIn("fx/04: 12 is not a pull request's or a CI run's URL", self.cli('fx', '--set', 'fx/04', 'status=done', code=1).stderr)
            self.assertEqual(front_matter.parse(odd.read_text())['status'], 'implementing')
            # A recorded PR proves nothing by itself: done asks gh again.
            other = self.write_ticket('fx/02', status='implementing', extra=f'worker: inline\ndelivered_by: [{three}]\n')
            self.refresh_research('fx')
            refused = self.cli('fx', '--set', 'fx/02', 'status=done', code=1)
            self.assertIn(f'fx/02: {three} is OPEN, not merged', refused.stderr)
            self.assertEqual(front_matter.parse(other.read_text())['status'], 'implementing')
            self.cli('fx', '--check', '--delivered-by', one, code=2)
            # A block list of PRs is replaced whole, so an accepted ticket names only what was accepted.
            listed = self.write_ticket('fx/03', status='implementing',
                                       extra=f'worker: inline\ndelivered_by:\n  - {three}\n\n  # and\n  - {two}\n')
            self.refresh_research('fx')
            self.cli('fx', '--accept', 'fx/03', '--delivered-by', one)
            self.assertEqual(front_matter.parse(listed.read_text())['delivered_by'], [one])
            self.cli('fx', '--set', 'fx/03', 'status=done')

    def test_a_ticket_a_successful_ci_run_proves_is_accepted_by_it_and_done_only_while_gh_says_it_succeeded(self):
        # Work with no commit in the board's repository is accepted by a CI run gh reports completed and successful, as
        # merged PRs accept theirs.
        ok, failed, running, empty, queued, erred, unknown = (f'https://github.com/o/jose/actions/runs/{n}'
                                                              for n in (1, 2, 3, 4, 5, 6, 9))
        pr = 'https://github.com/o/configs/pull/1'
        runs = {ok: ('completed', 'success'), failed: ('completed', 'failure'), running: ('in_progress', ''), empty: None,
                queued: ('queued', 'success'), erred: ('completed', 'success', 1)}
        path = self.write_ticket('fx/01', status='implementing', extra='worker: inline\n')
        with self.gh({pr: ('MERGED', 'a' * 40)}, runs):
            for url, problem in ((failed, 'is completed (failure), not a successful run'),
                                 (running, 'is in_progress, not a successful run'),
                                 # A reply that names neither a status nor a conclusion proves nothing.
                                 (empty, 'is None, not a successful run'),
                                 (queued, 'is queued (success), not a successful run'),
                                 # A reply from a gh that failed is no answer, whatever it says.
                                 (erred, 'gh cannot read'),
                                 (unknown, 'gh cannot read')):
                with self.subTest(url=url):
                    refused = self.cli('fx', '--accept', 'fx/01', '--delivered-by', url, code=1)
                    self.assertIn(f'fx/01: {url} {problem}' if problem != 'gh cannot read' else f'fx/01: gh cannot read {url}',
                                  refused.stderr)
            # The run's id is a number, so no flag reaches gh in its place.
            for value in ('42', f'{ok}/job/7', f'{ok}\nstatus: done', 'https://github.com/o/jose/actions/runs/--help',
                          'https://github.com/o/jose/actions/runs/abc'):
                with self.subTest(value=value):
                    self.cli('fx', '--accept', 'fx/01', f'--delivered-by={value}', code=2)
            self.assertNotIn('delivered_by', path.read_text())
            self.cli('fx', '--accept', 'fx/01', '--delivered-by', ok, '--delivered-by', pr)
            self.assertEqual(sorted(front_matter.parse(path.read_text())['delivered_by']), sorted([pr, ok]))
            self.cli('fx', '--set', 'fx/01', 'status=done')
            self.assertEqual(front_matter.parse(path.read_text())['status'], 'done')
            self.cli('fx', '--check')
            # A recorded run proves nothing by itself: done asks gh again.
            other = self.write_ticket('fx/02', status='implementing', extra=f'worker: inline\ndelivered_by: [{failed}]\n')
            self.refresh_research('fx')
            refused = self.cli('fx', '--set', 'fx/02', 'status=done', code=1)
            self.assertIn(f'fx/02: {failed} is completed (failure), not a successful run', refused.stderr)
            self.assertEqual(front_matter.parse(other.read_text())['status'], 'implementing')
            # So it does for every one recorded, not the first alone.
            later = self.write_ticket('fx/03', status='implementing',
                                      extra=f'worker: inline\ndelivered_by: [{ok}, {failed}]\n')
            self.refresh_research('fx')
            refused = self.cli('fx', '--set', 'fx/03', 'status=done', code=1)
            self.assertIn(f'fx/03: {failed} is completed (failure), not a successful run', refused.stderr)
            self.assertEqual(front_matter.parse(later.read_text())['status'], 'implementing')
        self.cli('fx', '--check', '--delivered-by', ok, code=2)

    def test_an_interrupted_orchestrator_binding_write_leaves_the_old_binding_whole(self):
        # The binding is what holds the orchestrator at stop; a write cut short must not leave it empty.
        self.write_ticket("fx/01")
        path = self.root / ".scratch/fx/reports/orchestrator.json"
        self.orchestrate(CLAUDE_CODE_SESSION_ID="host-1")
        before = path.read_bytes()
        with patch("os.replace", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            self.orchestrate("--take-over", CLAUDE_CODE_SESSION_ID="host-2")
        assert path.read_bytes() == before
        assert [p.name for p in path.parent.iterdir() if p.name != path.name and not p.name.endswith(".lock")] == []

    def test_an_opencode_session_binds_the_orchestrator_by_its_exported_id(self):
        # OpenCode exports OPENCODE_SESSION_ID to the orchestrator's shell like the other hosts' variables.
        self.write_ticket("fx/01")
        self.orchestrate(OPENCODE_SESSION_ID="opencode-1")
        binding = json.loads((self.root / ".scratch/fx/reports/orchestrator.json").read_text())
        assert binding["sessions"] == ["opencode-1"], binding

    def test_an_antigravity_conversation_owns_the_orchestrator_lease(self):
        self.write_ticket("fx/01")
        self.orchestrate(ANTIGRAVITY_CONVERSATION_ID="agy-1")
        binding = json.loads((self.root / ".scratch/fx/reports/orchestrator.json").read_text())
        self.assertEqual(binding["sessions"], ["agy-1"])

    def bind(self, slug, session, *flags, pane=None, secondary=None, code=0):
        """`--orchestrate` through the normal command line, as one host session's shell runs it."""
        hosts = (*support.worker_lifecycle.SESSION_VARIABLES, "HERDR_PANE_ID")
        env = {key: value for key, value in os.environ.items() if key not in hosts}
        env.update({"CLAUDE_CODE_SESSION_ID": session, **({"HERDR_PANE_ID": pane} if pane else {})})
        if secondary:
            env["CODEX_SESSION_ID"] = secondary
        result = support.run_cli(SCRIPT, "--repo", str(self.root), slug, "--orchestrate", *flags, env=env)
        assert result.returncode == code, result.stdout + result.stderr
        return result

    def test_orchestrator_lease_requires_explicit_transfer(self):
        # Rule: a bind by another owner fails and leaves the lease's bytes alone; the same owner's bind renews it and
        # --take-over transfers it, recording both owners and the new revision, which every reader then sees.
        from jsonschema import Draft202012Validator
        from datetime import datetime
        schema = Draft202012Validator(json.loads((support.ROOT / "schemas/orchestrator.schema.json").read_text()))
        self.write_ticket("fx/01")
        path = self.root / ".scratch/fx/reports/orchestrator.json"
        path.parent.mkdir(parents=True)
        self.bind("fx", "host-1", "--autofix", pane="p1")
        first = json.loads(path.read_text())
        schema.validate(first)
        self.assertEqual({key: first[key] for key in ("owner", "sessions", "pane", "autofix", "revision")},
                         {"owner": "host-1", "sessions": ["host-1"], "pane": "p1", "autofix": True, "revision": 1})
        self.bind("fx", "host-1", pane="p1")
        renewed = json.loads(path.read_text())
        schema.validate(renewed)
        self.assertEqual((renewed["owner"], renewed["revision"], renewed["autofix"]), ("host-1", 2, False))
        self.assertLessEqual(datetime.fromisoformat(first["heartbeat"]), datetime.fromisoformat(renewed["heartbeat"]))

        before = path.read_bytes()
        refused = self.bind("fx", "host-2", code=1)
        self.assertIn("fx: held by host-1 (revision 2); bind again with --take-over to transfer it", refused.stderr)
        self.assertEqual(path.read_bytes(), before)

        self.bind("fx", "host-2", "--take-over")
        taken = json.loads(path.read_text())
        schema.validate(taken)
        self.assertEqual((taken["owner"], taken["sessions"], taken["revision"]), ("host-2", ["host-2"], 3))
        self.assertIn("transfer", taken)
        self.assertEqual({key: taken["transfer"][key] for key in ("from", "to", "revision")},
                         {"from": "host-1", "to": "host-2", "revision": 3})
        self.assertEqual(self.bind("fx", "host-2").stdout.count("host-2"), 2)  # Its renewal keeps the transfer record.
        self.assertEqual(json.loads(path.read_text())["transfer"]["from"], "host-1")
        factory = json.loads(self.cli("--factory").stdout)
        self.assertEqual([row["owner"] for row in factory["workstreams"]],
                         [{"name": "host-2", "sessions": ["host-2"], "pane": None}])
        panel = support.load_script("panel_state.py", "panel_state_lease")
        self.assertEqual([workstream.name for workstream in panel.tied(self.root, "host-2")], ["fx"])
        self.assertEqual(list(panel.tied(self.root, "host-1")), [])

        # Competing processes started together: the lock lets exactly one create the lease, the rest see it held.
        self.write_ticket("fy/01")
        procs = [subprocess.Popen([sys.executable, "-B", str(SCRIPT), "--repo", str(self.root), "fy", "--orchestrate"],
                                  env={**os.environ, "CLAUDE_CODE_SESSION_ID": f"racer-{n}"},
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for n in range(8)]
        outcomes = [(proc.communicate(), proc.returncode) for proc in procs]
        winners = [n for n, (_, code) in enumerate(outcomes) if code == 0]
        self.assertEqual(len(winners), 1, outcomes)
        held = json.loads((self.root / ".scratch/fy/reports/orchestrator.json").read_text())
        self.assertEqual((held["owner"], held["revision"]), (f"racer-{winners[0]}", 1))
        self.assertTrue(all("held by" in streams[1] for streams, code in outcomes if code))

    def test_a_binding_without_a_lease_is_refused(self):
        # Rule (ADR 0013): a binding without an owner or an integer revision is no lease: it is never read as held by
        # its first session, its pane or revision 0. Every bind refuses it unchanged until --take-over replaces it.
        self.write_ticket("fx/01")
        path = self.root / ".scratch/fx/reports/orchestrator.json"
        path.parent.mkdir(parents=True)
        lease = {"owner": "host-1", "sessions": ["host-1"], "pane": "p1", "autofix": False,
                 "heartbeat": "2026-12-18T00:00:00Z", "revision": 4}
        for name, binding in (("before leases", {"pane": "p1", "sessions": ["host-1"], "autofix": False}),
                              ("pane only", {"pane": "p1", "sessions": [], "autofix": False}),
                              ("no owner", {key: value for key, value in lease.items() if key != "owner"}),
                              ("no revision", {key: value for key, value in lease.items() if key != "revision"}),
                              ("text revision", dict(lease, revision="4"))):
            with self.subTest(binding=name):
                path.write_text(json.dumps(binding))
                before = path.read_bytes()
                for session in ("host-1", "host-2"):
                    refused = self.bind("fx", session, pane="p1", code=1)
                    self.assertIn("is not a whole binding; bind again with --take-over", refused.stderr)
                    self.assertEqual(path.read_bytes(), before)
                self.bind("fx", "host-2", "--take-over", pane="p1")
                replaced = json.loads(path.read_text())
                self.assertEqual((replaced["owner"], replaced["revision"]), ("host-2", 1))
        path.write_text(json.dumps({"pane": "p1", "sessions": ["host-1"], "autofix": False}))
        self.assertIsNone(json.loads(self.cli("--factory").stdout)["workstreams"][0]["owner"])

    def test_an_inherited_secondary_session_cannot_renew_someone_elses_lease(self):
        self.write_ticket('fx/01')
        path = self.root / '.scratch/fx/reports/orchestrator.json'
        self.bind('fx', 'owner-A', secondary='shared')
        before = path.read_bytes()
        refused = self.bind('fx', 'owner-B', '--autofix', secondary='shared', code=1)
        self.assertIn('held by owner-A', refused.stderr)
        self.assertEqual(path.read_bytes(), before)
        self.bind('fx', 'owner-A', secondary='new')
        self.bind('fx', 'owner-B', '--take-over', secondary='new')
        lease = json.loads(path.read_bytes())
        self.assertEqual((lease['owner'], lease['sessions'], lease['revision']), ('owner-B', ['owner-B', 'new'], 3))
        self.assertEqual({k: lease['transfer'][k] for k in ('from', 'to', 'revision')},
                         {'from': 'owner-A', 'to': 'owner-B', 'revision': 3})

    def test_a_board_with_refused_files_exits_naming_the_first_of_them_alone(self):
        self.write_ticket('aa/01')
        for slug in ('bb', 'cc'):
            support.ticket_file(self.root, f'{slug}/one', path=self.root / '.scratch' / slug / 'issues' / '01-task.md')
        refused = self.cli('--check', code=1).stderr
        self.assertEqual(refused, f"{self.root.resolve() / '.scratch/bb/issues/01-task.md'}: invalid ticket id 'bb/one'\n")

    def test_check_refuses_a_need_outside_the_probe_vocabulary_naming_the_allowed_needs(self):
        allowed = 'network, docker, setuid, repo-write, dev-fd'
        self.write_ticket('fx/01', extra='needs: [docker, dev-fd]\n')
        self.cli('--check')
        self.write_ticket('fx/01', extra='needs: [docker, gpu]\n')
        refused = self.cli('--check', code=1).stderr
        assert refused == f"fx/01: needs 'gpu' is not one of {allowed}\n", refused
        self.write_ticket('fx/01', extra='needs: docker\n')
        refused = self.cli('--check', code=1).stderr
        assert refused == f"fx/01: needs must be a bracketed list of {allowed}\n", refused

    def test_check_refuses_a_ticket_whose_skills_is_not_a_list_and_passes_one_without_the_key(self):
        # Rule: a `skills` that is not a list is refused; a ticket without the key (written before it) passes, as with `needs`.
        self.write_ticket('fx/01', extra='skills: [a, b]\n')
        self.cli('--check')
        self.write_ticket('fx/01', extra='skills: a\n')
        refused = self.cli('--check', code=1).stderr
        assert refused == "fx/01: skills must be a bracketed list (write skills: [] when it names none)\n", refused
        self.write_ticket('fx/01', skills=None)
        self.cli('--check')

    def test_a_ticket_with_block_lists_is_scheduled_like_one_with_bracketed_lists(self):
        # Rule: `touches:`, `devices:` and `blocked_by:` written as `- item` lines hold the same areas, devices and
        # dependencies as the bracketed form.
        path = self.write_ticket('active/01')
        path.write_text('---\nticket: active/01\nstatus: ready\nblocked_by:\n  - active/02\ntouches:\n  - docs\n'
                        '  - runtime\ndevices:\n  - ios\nskills: []\n---\n')
        self.write_ticket('active/02', 'done', touches='unrelated')
        assert [t['ticket'] for t in json.loads(self.cli('active').stdout)] == ['active/01']
        self.write_ticket('other/02', 'implementing', touches='runtime')
        assert json.loads(self.cli('active').stdout) == []
        self.write_ticket('other/02', 'implementing', touches='unrelated')
        self.write_ticket('active/02', 'implementing', touches='unrelated')
        assert json.loads(self.cli('active').stdout) == []

    def test_set_writes_into_the_front_matter_of_a_ticket_that_ends_at_its_closing_delimiter(self):
        # Rule: a ticket with no body after the closing `---` takes new fields before it, not after it.
        path = self.write_ticket('active/01', 'implementing')
        path.write_text(path.read_text().rstrip('\n'))
        self.cli('active', '--set', 'active/01', 'status=blocked', 'blocker=waiting')
        fm = front_matter.parse(path.read_text())
        assert (fm['status'], fm['blocker']) == ('blocked', 'waiting'), path.read_text()
        assert path.read_text().endswith('\n---'), path.read_text()

    def test_board_reads_validates_and_repairs_ticket_state(self):
        write_ticket, cli = self.write_ticket, self.cli
        active = write_ticket('active/01')
        history = self.root / '.scratch/history/issues/old.md'
        history.parent.mkdir(parents=True)
        history.write_text('# Historical issue\nNo machine ticket state.\n')
        assert [item['ticket'] for item in json.loads(cli('active').stdout)] == ['active/01']
        history.write_text('---\nstatus: closed\n---\n# Historical tracker note\n')
        cli('active', '--check')

        write_ticket('active/01', 'typo')
        assert 'typo' in cli('active', '--board').stdout
        assert 'status' in cli('active', '--check', code=1).stderr
        cli('active', '--set', 'active/01', 'status=ready')
        cli('active', '--check')
        active.write_text(active.read_text().replace('status: ready\n', ''))
        assert '<missing>' in cli('active', '--board').stdout
        cli('active', '--set', 'active/01', 'status=ready')
        cli('active', '--check')

        write_ticket('other/01', 'implementing')
        assert json.loads(cli('active').stdout) == []
        write_ticket('other/01', 'implementing', touches='unrelated')
        assert json.loads(cli('active', '--max-live', '1').stdout) == []
        write_ticket('other/01', 'verifying', touches='unrelated', devices='ios')
        write_ticket('active/01', 'done', devices='ios')
        assert 'held by other/01' in cli('active', '--can-verify', 'active/01', code=1).stdout

        write_ticket('active/01', blocked='missing/01')
        assert 'does not exist' in cli('active', '--check', code=1).stderr
        write_ticket('active/01', blocked='other/01')
        write_ticket('other/01', blocked='active/01')
        assert 'dependency cycle' in cli('active', '--check', code=1).stderr
        duplicate = active.with_name('02-duplicate.md')
        duplicate.write_text(active.read_text())
        assert 'duplicate ticket' in cli('active', '--board', code=1).stderr
        duplicate.unlink()
        history.write_text('---\nstatus: implementing\ntouches: [runtime]\n---\n')
        assert 'missing ticket' in cli('active', '--board', code=1).stderr

    def test_cli_enforces_local_status_edges(self):
        allowed = {
            'ready': 'ready implementing blocked done',
            'blocked': 'blocked ready implementing done',
            'implementing': 'implementing ready reviewing fixing verifying blocked done',
            'reviewing': 'reviewing implementing fixing verifying blocked done',
            'fixing': 'fixing implementing reviewing verifying blocked done',
            'verifying': 'verifying fixing blocked done',
            'done': 'done verifying blocked',
        }
        self.commit('main head')
        pull = 'https://github.com/o/r/pull/1'
        with self.gh({pull: ('MERGED', 'a' * 40)}):
            for origin, destinations in allowed.items():
                for target in allowed:
                    with self.subTest(origin=origin, target=target):
                        path = self.write_ticket('active/01', origin, extra=f'delivered_by: [{pull}]\n')
                        before = path.read_bytes()
                        args = ['active', '--set', 'active/01', f'status={target}']
                        if target == 'blocked':
                            args.append('blocker=paused for evidence')
                        if target in destinations.split():
                            self.cli(*args)
                            fields = front_matter.parse(path.read_text())
                            self.assertEqual(fields['status'], target)
                            self.assertEqual(fields.get('blocker'), 'paused for evidence' if target == 'blocked' else None)
                        else:
                            refusal = self.cli(*args, code=1)
                            self.assertEqual(refusal.stderr,
                                             f'active/01: cannot change status from {origin} to {target}\n')
                            self.assertEqual(path.read_bytes(), before)

    def test_a_ticket_remains_complete_when_the_writer_exits_at_publication(self):
        crash = """
import os, runpy, sys
from pathlib import Path

point, target, script, *args = sys.argv[1:]
replace = os.replace

def exit_at_publication(source, destination):
    if Path(destination) != Path(target):
        return replace(source, destination)
    if point == 'after':
        replace(source, destination)
    os._exit(97)

os.replace = exit_at_publication
sys.argv = [script, *args]
runpy.run_path(script, run_name='__main__')
"""
        for point in ('before', 'after'):
            with self.subTest(point=point):
                path = self.write_ticket('active/01', 'implementing')
                original = path.read_bytes() + b'# Ticket body\n\nPreserve this text.\n'
                path.write_bytes(original)
                published = original.replace(b'status: implementing\n', b'status: blocked\n', 1)
                published = published.replace(b'\n---\n', b'\nblocker: device offline\n---\n', 1)
                args = ('active', '--set', 'active/01', 'status=blocked', 'blocker=device offline')
                crashed = subprocess.run([sys.executable, '-B', '-c', crash, point, str(path.resolve()), str(SCRIPT),
                                          '--repo', str(self.root), *args], capture_output=True, text=True, timeout=10)
                self.assertEqual(path.read_bytes(), original if point == 'before' else published)
                self.assertEqual(crashed.returncode, 97, crashed.stdout + crashed.stderr)
                self.cli('active', '--check')
                self.cli(*args)
                self.assertEqual(path.read_bytes(), published)
                self.cli(*args)
                self.assertEqual(path.read_bytes(), published)

    def test_a_competing_status_change_is_checked_after_the_first_writer_publishes(self):
        interleave = """
import fcntl, os, runpy, sys
from pathlib import Path

mode, target, script, *args = sys.argv[1:]
target = Path(target)
replace, flock = os.replace, fcntl.flock

def at_replace(source, destination):
    if Path(destination) == target:
        print('publishing', flush=True)
        sys.stdin.readline()
    return replace(source, destination)

def at_lock(handle, operation):
    if Path(handle.name) == target.with_name(target.name + '.lock'):
        print('locking', flush=True)
    return flock(handle, operation)

os.replace = at_replace
if mode == 'competing':
    fcntl.flock = at_lock
sys.argv = [script, *args]
runpy.run_path(script, run_name='__main__')
"""
        pull = 'https://github.com/o/r/pull/1'
        path = self.write_ticket('active/01', 'implementing', extra=f'delivered_by: [{pull}]\n')
        support.research_fixture(path.parent.parent,['active/01'])
        expected = path.read_bytes().replace(b'status: implementing\n', b'status: done\n', 1)

        def writer(mode, status):
            return subprocess.Popen(
                [sys.executable, '-B', '-c', interleave, mode, str(path.resolve()), str(SCRIPT),
                 '--repo', str(self.root), 'active', '--set', 'active/01', f'status={status}'],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )

        def checkpoint(process):
            self.assertTrue(select.select([process.stdout], [], [], 10)[0], 'writer did not reach its checkpoint')
            return process.stdout.readline().strip()

        with self.gh({pull: ('MERGED', 'a' * 40)}), writer('first', 'done') as first:
            try:
                self.assertEqual(checkpoint(first), 'publishing')
                with writer('competing', 'ready') as second:
                    try:
                        self.assertIn(checkpoint(second), ('locking', 'publishing'))
                        output = first.communicate(input='continue\n', timeout=10)
                        self.assertEqual(first.returncode, 0, output)
                        stdout, stderr = second.communicate(input='continue\n', timeout=10)
                        self.assertEqual(second.returncode, 1, stdout + stderr)
                        self.assertEqual(stderr, 'active/01: cannot change status from done to ready\n')
                        self.assertEqual(path.read_bytes(), expected)
                    finally:
                        if second.poll() is None:
                            second.kill()
            finally:
                if first.poll() is None:
                    first.kill()

    def test_blocking_a_ticket_needs_a_reason_recorded_on_the_ticket(self):
        # Rule: `status=blocked` is refused without `blocker=<reason>`, leaving the ticket as it was; with one,
        # the ticket's front matter keeps the status and the reason.
        path = self.write_ticket('active/01', 'implementing')
        before = path.read_text()
        refused = self.cli('active', '--set', 'active/01', 'status=blocked', code=1)
        assert refused.stderr == ('active/01: status=blocked needs the reason too: '
                                  '--set active/01 status=blocked blocker=<reason>\n'), refused.stderr
        assert path.read_text() == before
        self.cli('active', '--set', 'active/01', 'status=blocked', 'blocker=  ', code=1)
        assert path.read_text() == before
        self.cli('active', '--set', 'active/01', 'status=blocked', 'blocker=recall is 50, worse than baseline 100')
        fm = front_matter.parse(path.read_text())
        assert (fm['status'], fm['blocker']) == ('blocked', 'recall is 50, worse than baseline 100'), fm

    def test_a_stored_blocker_is_cleared_on_unblocking_and_never_reused(self):
        # Rule: leaving `blocked` clears the stored reason; blocking again needs a new one, and the refusal says the
        # stored one is not reused.
        path = self.write_ticket('active/01', 'blocked', extra='blocker: device offline\n')
        refused = self.cli('active', '--set', 'active/01', 'status=blocked', code=1)
        assert refused.stderr == ('active/01: status=blocked needs the reason too, even with one stored '
                                  "('device offline'): --set active/01 status=blocked blocker=<reason>\n"), refused.stderr
        self.cli('active', '--set', 'active/01', 'status=ready')
        fm = front_matter.parse(path.read_text())
        assert (fm['status'], 'blocker' in fm) == ('ready', False), fm

    def test_a_ticket_moved_into_implementing_records_the_workstream_head_it_starts_from(self):
        # Rule: the first move into implementing records `start:`, the workstream branch head (main when the workstream
        # has none); a recorded start never changes, and a ticket already live is not given one.
        start = lambda path: front_matter.parse(path.read_text()).get('start')
        first = self.write_ticket('active/01')
        before = first.read_text()
        refused = self.cli('active', '--set', 'active/01', 'status=implementing', code=1,research=False).stderr
        self.assertIn('No Git target', refused)
        assert first.read_text() == before
        on_main = self.commit('main head')
        self.cli('active', '--set', 'active/01', 'status=implementing')
        assert start(first) == on_main, first.read_text()
        self.git('switch', '-q', '-c', 'feat/active')
        workstream_head = self.commit('workstream head')
        self.git('switch', '-q', 'main')
        self.commit('main moves on')
        for status in ('ready', 'blocked'):
            path = self.write_ticket('active/02', status, touches='docs', extra='blocker: waits\n')
            self.refresh_research('active')
            self.cli('active', '--set', 'active/02', 'status=implementing')
            assert start(path) == workstream_head, (status, path.read_text())
        self.cli('active', '--set', 'active/02', 'status=reviewing')
        self.cli('active', '--set', 'active/02', 'status=implementing')
        assert start(path) == workstream_head, path.read_text()
        self.cli('active', '--set', 'active/02', 'status=ready')
        self.git('switch', '-q', 'feat/active')
        self.commit('the workstream moves on')
        self.refresh_research('active')
        self.cli('active', '--set', 'active/02', 'status=implementing')
        assert start(path) == workstream_head, path.read_text()
        for status in ('reviewing', 'fixing', 'implementing'):
            live = self.write_ticket('active/03', status, touches='tests')
            self.refresh_research('active')
            self.cli('active', '--set', 'active/03', 'status=implementing')
            assert start(live) is None, (status, live.read_text())

    def test_start_is_set_by_hand_only_while_absent_and_only_to_a_commit(self):
        # Rule: `--set start=<sha>` records a missing start; changing a recorded one is refused, file unchanged.
        path = self.write_ticket('active/01', 'reviewing')
        first, second = self.commit('first'), self.commit('second')
        for value in ('main', first[:7], first.upper(), '-' + first[1:], 'f' * 40, ''):
            refused = self.cli('active', '--set', 'active/01', f'start={value}', code=1).stderr
            assert refused == f'active/01: start={value} is not a 40-hex commit of this repository\n', (value, refused)
        self.cli('active', '--set', 'active/01', f'start={first}')
        recorded = path.read_text()
        assert front_matter.parse(recorded)['start'] == first, recorded
        for value in (second, first):
            refused = self.cli('active', '--set', 'active/01', f'start={value}', code=1).stderr
            assert refused == f'active/01: start is {first} already and never changes\n', (value, refused)
            assert path.read_text() == recorded

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.root), '-c', 'user.name=t', '-c', 'user.email=t@t', *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, message):
        self.git('commit', '-q', '--allow-empty', '-m', message)
        return self.git('rev-parse', 'HEAD')

    def write_report(self, base, branch=None, commits=(), body='', number='01', returned=None):
        """A ticket report; a delegated ticket's (one off the workstream branch) is returned by a collected worker attempt
        unless returned=False."""
        report = self.root / f'.scratch/inline/reports/{number}.md'
        report.parent.mkdir(parents=True, exist_ok=True)
        branch_line = f'branch: {branch}\n' if branch else ''
        listed = ''.join(f'- Commit: {sha}\n' for sha in commits)
        report.write_text(f'base: `{base}`\n{branch_line}## Implemented\n{listed}- [x] done\n{body}')
        if returned if returned is not None else branch != 'feat/inline':
            stem = next((self.root / '.scratch/inline/issues').glob(f'{number}-*.md')).stem.split('-', 1)[1]
            default = f'inline/{stem}'
            self.attempts = getattr(self, 'attempts', 0) + 1
            at = subprocess.run(['git', '-C', str(self.root), 'rev-parse', '--verify', '--quiet',
                                 f'{branch or default}^{{commit}}'], capture_output=True, text=True)
            support.collected_attempt(self.root, 'inline', f'inline/{number}/implementation-{self.attempts}', report,
                                      head=at.stdout.strip() or 'none')

    def test_acceptance_checks_the_branch_the_report_records(self):
        self.write_ticket('inline/01', 'implementing')
        base = self.commit('base')
        self.git('switch', '-q', '-c', 'feat/inline')
        self.write_report(base, 'feat/inline', returned=False)
        assert 'no commit past base on feat/inline' in self.cli('inline', '--accept', 'inline/01', code=1).stderr
        work = self.commit('ticket work')
        self.write_report(base, 'feat/inline', [work])
        self.refresh_research('inline')
        assert 'carry the evidence' in self.cli('inline', '--accept', 'inline/01').stdout
        self.write_report(base, returned=False)
        assert 'inline/task' in self.cli('inline', '--accept', 'inline/01', code=1).stderr
        self.write_report(base, body=f'Checked branch: feat/inline\nbranch: feat/inline\n', returned=False)
        assert 'inline/task' in self.cli('inline', '--accept', 'inline/01', code=1).stderr

    def test_a_report_without_a_branch_line_is_checked_on_the_branch_named_after_the_ticket_title(self):
        # Rule: a ticket's default branch is <slug>/<file stem without NN->, with no ticket number in it.
        stem = 'show-a-running-worker-as-running'
        support.ticket_file(self.root, 'inline/01', 'implementing', path=self.root / f'.scratch/inline/issues/01-{stem}.md')
        base = self.commit('base')
        self.git('branch', 'feat/inline')
        self.write_report(base, returned=False)
        refused = self.cli('inline', '--accept', 'inline/01', code=1)
        assert (f'inline/01: branch inline/{stem}, the board\'s name for this ticket, does not exist; name the ticket '
                f'branch so, or record its branch as `branch: <name>` in the report\'s first lines') in refused.stderr, refused.stderr
        self.git('switch', '-q', '-c', f'inline/{stem}')
        work = self.commit('ticket work')
        self.write_report(base, commits=[work], returned=False)
        report = self.root / '.scratch/inline/reports/01.md'
        support.collected_attempt(self.root, 'inline', 'inline/01/implementation-1', report, head=work)
        self.refresh_research('inline')
        assert 'carry the evidence' in self.cli('inline', '--accept', 'inline/01').stdout

    def test_a_builder_commit_in_its_orchestrators_checkout_is_not_accepted(self):
        # A builder that commits on the workstream's branch in its orchestrator's checkout leaves its ticket branch at base;
        # acceptance refuses a ticket branch with no commit past base.
        self.write_ticket('inline/01', 'implementing')
        base = self.commit('base')
        self.git('branch', 'inline/task')
        self.git('switch', '-q', '-c', 'feat/inline')
        stray = self.commit('ticket work, committed in the orchestrator checkout')
        self.write_report(base, commits=[stray])
        refused = self.cli('inline', '--accept', 'inline/01', code=1)
        assert refused.stderr == 'inline/01: no commit past base on inline/task\n', refused.stderr

    def test_a_shared_workstream_branch_counts_only_the_commits_the_report_lists(self):
        self.write_ticket('inline/01', 'implementing')
        base = self.commit('base')
        self.git('switch', '-q', '-c', 'feat/inline')
        other = self.commit('another ticket merged here')
        self.write_report(base, 'feat/inline')
        assert 'no listed commit' in self.cli('inline', '--accept', 'inline/01', code=1).stderr
        self.write_report(base, 'feat/inline', [base])
        assert 'no listed commit' in self.cli('inline', '--accept', 'inline/01', code=1).stderr
        self.write_report(base, 'feat/inline', [other])
        self.cli('inline', '--accept', 'inline/01')
        self.write_report(base, 'feat/inline', body=f'- Evidence: reports/evidence/01/1/{other}/\n')
        assert 'no listed commit' in self.cli('inline', '--accept', 'inline/01', code=1).stderr
        self.git('switch', '-q', 'main')
        off_branch = self.commit('on main, not on the workstream branch')
        self.git('switch', '-q', '-c', 'side', 'feat/inline')
        unmerged = self.commit('past base but never merged into the workstream branch')
        self.git('switch', '-q', 'feat/inline')
        self.commit('later work on the workstream branch')
        for sha in (off_branch, base, unmerged):
            self.write_report(other, 'feat/inline', [sha])
            assert 'no listed commit' in self.cli('inline', '--accept', 'inline/01', code=1).stderr, sha

    def test_a_ticket_is_done_only_once_a_passing_acceptance_is_in_the_workstream_branch(self):
        self.write_ticket('inline/01', 'implementing', extra='worker:\n')
        base = self.commit('base')
        self.git('switch', '-q', '-c', 'feat/inline')
        refused = self.cli('inline', '--set', 'inline/01', 'status=done', code=1)
        assert 'inline/01: status=done needs a passing --accept first' in refused.stdout + refused.stderr, refused
        work = self.commit('ticket work')
        # Only a passing --accept records it, not --set, even through a line separator Python splits lines on.
        self.cli('inline', '--set', 'inline/01', f'accepted={work}', code=1)
        self.cli('inline', '--set', 'inline/01', f'worker=b\u2028accepted: {work}', code=1)
        self.cli('inline', '--set', 'inline/01', 'status=done', code=1)
        self.write_report(base, 'feat/inline', [work])
        self.refresh_research('inline')
        self.cli('inline', '--accept', 'inline/01')
        assert f'accepted: {work}' in (self.root / '.scratch/inline/issues/01-task.md').read_text()
        # An acceptance that fails again withdraws the earlier one.
        self.write_report(base, 'feat/inline')
        self.cli('inline', '--accept', 'inline/01', code=1)
        self.cli('inline', '--set', 'inline/01', 'status=done', code=1)
        self.write_report(base, 'feat/inline', [work])
        self.cli('inline', '--accept', 'inline/01')
        # So does one whose report is gone.
        report = self.root / '.scratch/inline/reports/01.md'
        kept = report.read_text()
        report.unlink()
        self.cli('inline', '--accept', 'inline/01', code=1)
        self.cli('inline', '--set', 'inline/01', 'status=done', code=1)
        report.write_text(kept)
        self.cli('inline', '--accept', 'inline/01')
        # A report revised after its acceptance is not the one accepted, whether or not --accept ran again.
        report.write_text(kept + '- [x] added after acceptance\n')
        refused = self.cli('inline', '--set', 'inline/01', 'status=done', code=1)
        assert 'inline/01: the report changed after its --accept; accept it again' in refused.stdout + refused.stderr
        report.write_text(kept)
        self.cli('inline', '--set', 'inline/01', 'status=done')
        # A delegated ticket's accepted head must also be merged into the workstream branch.
        self.write_stacked_ticket('02', 'second', touches='docs')
        self.git('switch', '-q', '-c', 'inline/second')
        self.write_files({'second.txt': 'delegated\n'})
        delegated = self.commit('delegated ticket work')
        self.write_report(work, commits=[delegated], number='02')
        self.refresh_research('inline')
        self.cli('inline', '--accept', 'inline/02')
        refused = self.cli('inline', '--set', 'inline/02', 'status=done', code=1)
        assert f'inline/02: accepted {delegated} is not in feat/inline' in refused.stdout + refused.stderr, refused
        self.git('switch', '-q', 'feat/inline')
        self.git('merge', '-q', '--ff-only', 'inline/second')
        self.refresh_research('inline')
        self.cli('inline', '--set', 'inline/02', 'status=done')

    def accepted_ticket_branch(self, *changes):
        """inline/01 accepted on inline/second, forked from feat/inline, one commit per (file, text) change."""
        self.write_stacked_ticket('01', 'second')
        base = self.commit('base')
        self.git('switch', '-q', '-c', 'feat/inline')
        self.git('switch', '-q', '-c', 'inline/second')
        commits = []
        for name, text in changes:
            self.write_files({name: text})
            commits.append(self.commit(f'add {name}'))
        self.write_report(base, commits=commits)
        self.cli('inline', '--accept', 'inline/01')
        self.git('switch', '-q', 'feat/inline')
        return commits

    def test_a_ticket_rebased_onto_a_moved_workstream_and_fast_forwarded_is_done(self):
        # Integration is proven by patch equivalence, because rebasing gives the commits new ids.
        self.accepted_ticket_branch(('a.txt', 'a\n'), ('b.txt', 'b\n'))
        self.write_files({'moved.txt': 'the workstream moved after the fork\n'})
        self.commit('the workstream moves on')
        self.git('switch', '-q', 'inline/second')
        self.git('rebase', '-q', 'feat/inline')
        self.git('switch', '-q', 'feat/inline')
        self.git('merge', '-q', '--ff-only', 'inline/second')
        self.refresh_research('inline')
        self.cli('inline', '--set', 'inline/01', 'status=done')

    def test_a_ticket_rebased_cleanly_past_a_nearby_workstream_edit_is_done(self):
        # A clean rebase can change a commit's context lines, not its change, so it still counts as landed.
        lines = [f'line {n}' for n in range(40)]
        self.write_files({'shared.txt': '\n'.join(lines) + '\n'})
        self.accepted_ticket_branch(('shared.txt', '\n'.join(lines[:20] + ['the ticket'] + lines[21:]) + '\n'))
        self.write_files({'shared.txt': '\n'.join(lines[:22] + ['the workstream'] + lines[23:]) + '\n'})
        self.commit('the workstream edits two lines away')
        self.git('switch', '-q', 'inline/second')
        self.git('rebase', '-q', 'feat/inline')
        self.git('switch', '-q', 'feat/inline')
        self.git('merge', '-q', '--ff-only', 'inline/second')
        self.refresh_research('inline')
        self.cli('inline', '--set', 'inline/01', 'status=done')

    def test_a_clean_rebase_lands_whatever_the_diff_attributes_and_environment(self):
        # The landing check reads changes as text, without context and without external converters, so neither a
        # `-diff` attribute, a broken textconv driver nor GIT_DIFF_OPTS turns a clean rebase into a refusal.
        lines = [f'line {n}' for n in range(40)]
        self.write_files({'.gitattributes': '*.lock -diff\n*.x diff=nx\n', 'pkg.lock': '\n'.join(lines) + '\n',
                          'notes.x': 'notes\n'})
        self.git('config', 'diff.nx.textconv', '/nonexistent/textconv')
        self.accepted_ticket_branch(('pkg.lock', '\n'.join(lines[:10] + ['the ticket'] + lines[11:]) + '\n'))
        self.write_files({'pkg.lock': '\n'.join(lines[:12] + ['the workstream'] + lines[13:]) + '\n',
                          'notes.x': 'more notes\n'})
        self.commit('the workstream edits two lines away')
        self.git('switch', '-q', 'inline/second')
        self.git('rebase', '-q', 'feat/inline')
        self.git('switch', '-q', 'feat/inline')
        self.git('merge', '-q', '--ff-only', 'inline/second')
        with patch.dict(os.environ, {'GIT_DIFF_OPTS': '-u5'}):
            self.refresh_research('inline')
            self.cli('inline', '--set', 'inline/01', 'status=done')

    def test_a_rebased_ticket_that_adds_a_binary_file_is_done(self):
        # A binary change lands like any other; reading it must not break the check.
        self.accepted_ticket_branch(('logo.png', b'\x89PNG\r\n\x1a\n\x00\x01\xff'))
        self.write_files({'moved.txt': 'the workstream moved after the fork\n'})
        self.commit('the workstream moves on')
        self.git('switch', '-q', 'inline/second')
        self.git('rebase', '-q', 'feat/inline')
        self.git('switch', '-q', 'feat/inline')
        self.git('merge', '-q', '--ff-only', 'inline/second')
        self.refresh_research('inline')
        self.cli('inline', '--set', 'inline/01', 'status=done')

    def test_a_ticket_is_not_done_while_its_binary_change_is_missing(self):
        # Two different edits of one binary file are different changes, even when their bytes share a prefix.
        self.write_files({'d.bin': b'HDR\x00old-content\n'})
        self.accepted_ticket_branch(('d.bin', b'HDR\x00TICKET-content\n'))
        self.write_files({'d.bin': b'HDR\x00WORKSTREAM-content\n'})
        self.commit('the workstream edits the binary its own way')
        self.cli('inline', '--set', 'inline/01', 'status=done', code=1)

    def test_a_submodule_pointer_ignored_by_gitmodules_still_has_to_land(self):
        # A pointer change hidden by `ignore = all` in .gitmodules is a change, never a commit that changes nothing.
        self.write_stacked_ticket('01', 'second')
        self.write_files({'.gitmodules': '[submodule "vendor"]\n\tpath = vendor\n\turl = ./vendor\n\tignore = all\n'})
        base = self.commit('base')
        self.git('switch', '-q', '-c', 'feat/inline')
        self.git('switch', '-q', '-c', 'inline/second')
        self.git('update-index', '--add', '--cacheinfo', f'160000,{base},vendor')
        bump = self.commit('point vendor at the base')
        self.write_report(base, commits=[bump])
        self.cli('inline', '--accept', 'inline/01')
        self.git('switch', '-q', 'feat/inline')
        self.cli('inline', '--set', 'inline/01', 'status=done', code=1)

    def test_a_fast_forwarded_ticket_is_done_on_a_git_without_attr_source(self):
        # A ticket the workstream already contains is landed on any git; only a rebased one needs patch ids.
        self.accepted_ticket_branch(('a.txt', 'a\n'))
        self.git('merge', '-q', '--ff-only', 'inline/second')
        self.refresh_research('inline')
        old = self.root.parent / f'{self.root.name}-oldgit'
        old.mkdir()
        real = shutil.which('git')
        (old / 'git').write_text(f'#!/bin/sh\ncase "$1" in --attr-source=*) exit 129;; esac\nexec {real} "$@"\n')
        (old / 'git').chmod(0o755)
        self.addCleanup(shutil.rmtree, old)
        with patch.dict(os.environ, {'PATH': f'{old}{os.pathsep}{os.environ["PATH"]}'}):
            self.cli('inline', '--set', 'inline/01', 'status=done')
            # A rebased one there is refused, and the refusal says the git is too old.
            self.write_stacked_ticket('02', 'third', touches='docs')
            self.git('switch', '-q', '-c', 'inline/third')
            self.write_files({'b.txt': 'b\n'})
            third = self.commit('third ticket')
            self.write_report(self.git('rev-parse', 'feat/inline'), commits=[third], number='02')
            self.refresh_research('inline')
            self.cli('inline', '--accept', 'inline/02')
            self.git('switch', '-q', 'feat/inline')
            self.write_files({'moved.txt': 'moved\n'})
            self.commit('the workstream moves on')
            self.git('switch', '-q', 'inline/third')
            self.git('rebase', '-q', 'feat/inline')
            self.git('switch', '-q', 'feat/inline')
            self.git('merge', '-q', '--ff-only', 'inline/third')
            self.refresh_research('inline')
            refused = self.cli('inline', '--set', 'inline/02', 'status=done', code=1)
            self.assertIn('needs git 2.40 or newer', refused.stderr)

    def test_a_rebased_submodule_pointer_ignored_by_gitmodules_lands(self):
        # A pointer change still has a patch id when .gitmodules says `ignore = all`, so a rebase can land it.
        self.write_stacked_ticket('01', 'second')
        self.write_files({'.gitmodules': '[submodule "vendor"]\n\tpath = vendor\n\turl = ./vendor\n\tignore = all\n'})
        base = self.commit('base')
        self.git('switch', '-q', '-c', 'feat/inline')
        self.git('switch', '-q', '-c', 'inline/second')
        self.git('update-index', '--add', '--cacheinfo', f'160000,{base},vendor')
        bump = self.commit('point vendor at the base')
        self.write_report(base, commits=[bump])
        self.cli('inline', '--accept', 'inline/01')
        self.git('switch', '-q', 'feat/inline')
        self.write_files({'moved.txt': 'the workstream moved after the fork\n'})
        self.commit('the workstream moves on')
        self.git('switch', '-q', 'inline/second')
        self.git('rebase', '-q', 'feat/inline')
        self.git('switch', '-q', 'feat/inline')
        self.git('merge', '-q', '--ff-only', 'inline/second')
        self.refresh_research('inline')
        self.cli('inline', '--set', 'inline/01', 'status=done')

    def test_a_clean_rebase_lands_whatever_the_users_attributes_file_says(self):
        # A -diff rule in the user's attributes file (core.attributesFile) does not make a clean rebase refuse.
        attributes = self.root.parent / f'{self.root.name}-attributes'
        attributes.write_text('*.lock -diff\n')
        self.addCleanup(attributes.unlink)
        self.git('config', 'core.attributesFile', str(attributes))
        lines = [f'line {n}' for n in range(40)]
        self.write_files({'pkg.lock': '\n'.join(lines) + '\n'})
        self.accepted_ticket_branch(('pkg.lock', '\n'.join(lines[:10] + ['the ticket'] + lines[11:]) + '\n'))
        self.write_files({'pkg.lock': '\n'.join(lines[:30] + ['the workstream'] + lines[31:]) + '\n'})
        self.commit('the workstream edits further down')
        self.git('switch', '-q', 'inline/second')
        self.git('rebase', '-q', 'feat/inline')
        self.git('switch', '-q', 'feat/inline')
        self.git('merge', '-q', '--ff-only', 'inline/second')
        self.refresh_research('inline')
        self.cli('inline', '--set', 'inline/01', 'status=done')

    def test_a_rebased_ticket_with_a_commit_that_changes_nothing_is_done(self):
        # Only commits with a change carry anything to land; a rebase gives a commit with none a new id.
        self.accepted_ticket_branch(('a.txt', 'a\n'), ('a.txt', 'a\n'))
        self.write_files({'moved.txt': 'the workstream moved after the fork\n'})
        self.commit('the workstream moves on')
        self.git('switch', '-q', 'inline/second')
        self.git('rebase', '-q', 'feat/inline')
        self.git('switch', '-q', 'feat/inline')
        self.git('merge', '-q', '--ff-only', 'inline/second')
        self.refresh_research('inline')
        self.cli('inline', '--set', 'inline/01', 'status=done')

    def test_a_ticket_whose_change_the_diff_settings_hide_is_not_done_until_it_lands(self):
        # A change the user's diff settings leave out of the log (here a submodule pointer under
        # diff.ignoreSubmodules=all) still has to land; it is never read as a commit that changes nothing.
        self.write_stacked_ticket('01', 'second')
        base = self.commit('base')
        self.git('switch', '-q', '-c', 'feat/inline')
        self.git('switch', '-q', '-c', 'inline/second')
        self.git('update-index', '--add', '--cacheinfo', f'160000,{base},vendor')
        bump = self.commit('point vendor at the base')
        self.write_report(base, commits=[bump])
        self.cli('inline', '--accept', 'inline/01')
        self.git('switch', '-q', 'feat/inline')
        self.git('config', 'diff.ignoreSubmodules', 'all')
        self.cli('inline', '--set', 'inline/01', 'status=done', code=1)
        self.git('merge', '-q', '--ff-only', 'inline/second')
        self.refresh_research('inline')
        self.cli('inline', '--set', 'inline/01', 'status=done')

    def test_a_ticket_with_commits_missing_from_the_workstream_is_refused_naming_rebase_and_fast_forward(self):
        # A partly landed ticket is not done, and the refusal names the step that lands the rest, whatever the user's
        # git colours its output with.
        self.git('config', 'color.ui', 'always')
        first, second = self.accepted_ticket_branch(('a.txt', 'a\n'), ('b.txt', 'b\n'))
        self.git('cherry-pick', first)
        self.refresh_research('inline')
        refused = self.cli('inline', '--set', 'inline/01', 'status=done', code=1)
        assert (f'inline/01: accepted {second} is not in feat/inline; rebase the ticket branch onto feat/inline '
                f'and fast-forward feat/inline to it, or, when that rebase resolved a conflict, --accept its resolved head, '
                f'before status=done\n') == refused.stderr, refused
        self.git('cherry-pick', second)
        self.refresh_research('inline')
        self.cli('inline', '--set', 'inline/01', 'status=done')

    def test_a_worker_result_counts_only_at_the_commit_it_names(self):
        # A symbolic head such as HEAD would be read in the orchestrator's checkout, not the worker's.
        self.write_ticket('inline/01', 'implementing')
        base = self.commit('base')
        self.git('switch', '-q', '-c', 'inline/task')
        work = self.commit('delegated ticket work')
        self.write_report(base, commits=[work], returned=False)
        report = self.root / '.scratch/inline/reports/01.md'
        support.collected_attempt(self.root, 'inline', 'inline/01/implementation-1', report, head='HEAD')
        refused = self.cli('inline', '--accept', 'inline/01', code=1)
        assert (f'inline/01: inline/01/implementation-1 returned its report at HEAD, not at inline/task head {work}'
                in refused.stderr), refused.stderr
        support.collected_attempt(self.root, 'inline', 'inline/01/implementation-2', report, head=work[:12])
        self.cli('inline', '--accept', 'inline/01')

    def test_a_collected_snapshot_vouches_for_the_canonical_report_with_its_content(self):
        # collect.md: collected reports stay immutable, so a worker's report may be collected as a snapshot.
        self.write_ticket('inline/01', 'implementing')
        base = self.commit('base')
        self.git('switch', '-q', '-c', 'inline/task')
        work = self.commit('delegated ticket work')
        self.write_report(base, commits=[work], returned=False)
        report = self.root / '.scratch/inline/reports/01.md'
        snapshot = report.with_name('01-attempt-1.md')
        snapshot.write_bytes(report.read_bytes())
        support.collected_attempt(self.root, 'inline', 'inline/01/implementation-1', snapshot, head=work)
        self.cli('inline', '--accept', 'inline/01')
        report.write_text(report.read_text() + '- [x] ticked afterwards\n')
        refused = self.cli('inline', '--accept', 'inline/01', code=1)
        assert ('inline/01: no collected worker attempt returned .scratch/inline/reports/01.md'
                in refused.stderr), refused.stderr

    def test_a_done_ticket_lent_to_e2e_as_verifying_returns_to_done_only_as_accepted_as_ever(self):
        # The E2E sentinel: a done ticket is set verifying and back. The way back is the one done gate, so a report
        # revised meanwhile is refused as it is anywhere else.
        self.write_ticket('inline/01', 'implementing', extra='worker:\n')
        self.write_ticket('inline/02', 'implementing', touches='docs')
        base = self.commit('base')
        self.git('switch', '-q', '-c', 'feat/inline')
        work = self.commit('ticket work')
        self.write_report(base, 'feat/inline', [work])
        self.cli('inline', '--accept', 'inline/01')
        self.cli('inline', '--set', 'inline/01', 'status=done')
        self.cli('inline', '--set', 'inline/01', 'status=verifying')
        self.cli('inline', '--set', 'inline/01', 'status=done')
        self.cli('inline', '--check')  # The round trip keeps the ticket's acceptance.
        report = self.root / '.scratch/inline/reports/01.md'
        kept = report.read_text()
        self.cli('inline', '--set', 'inline/01', 'status=verifying')
        report.write_text(kept + '- [x] added while verifying\n')
        refused = self.cli('inline', '--set', 'inline/01', 'status=done', code=1)
        assert 'inline/01: the report changed after its --accept; accept it again' in refused.stdout + refused.stderr
        # A ticket that was never done does not become done through the sentinel.
        self.cli('inline', '--set', 'inline/02', 'status=verifying')
        refused = self.cli('inline', '--set', 'inline/02', 'status=done', code=1)
        assert 'inline/02: status=done needs a passing --accept first' in refused.stdout + refused.stderr, refused

    def test_a_delegated_ticket_is_accepted_only_on_the_report_its_worker_returned(self):
        # A report changed after its worker returned it, by base lines or ticked criteria, does not pass --accept.
        self.write_ticket('inline/01', 'implementing')
        base = self.commit('base')
        self.git('switch', '-q', '-c', 'inline/task')
        work = self.commit('delegated ticket work')
        self.write_report(base, commits=[work], returned=False)
        report = self.root / '.scratch/inline/reports/01.md'
        refused = self.cli('inline', '--accept', 'inline/01', code=1)
        assert ('inline/01: no collected worker attempt returned .scratch/inline/reports/01.md'
                in refused.stderr), refused.stderr
        support.collected_attempt(self.root, 'inline', 'inline/01/implementation-1', report, head=work)
        self.cli('inline', '--accept', 'inline/01')
        # The report covers the head its worker returned it at, not a commit added to the branch afterwards.
        later = self.commit('a commit no worker reported')
        refused = self.cli('inline', '--accept', 'inline/01', code=1)
        assert (f'inline/01: inline/01/implementation-1 returned its report at {work}, not at inline/task head '
                f'{later}' in refused.stderr), refused.stderr
        self.git('reset', '-q', '--hard', work)
        report.write_text(report.read_text() + '- [x] a criterion the orchestrator ticked\n')
        refused = self.cli('inline', '--accept', 'inline/01', code=1)
        assert ('inline/01: .scratch/inline/reports/01.md changed after inline/01/implementation-1 returned it'
                in refused.stderr), refused.stderr
        # Relabelling it as inline work on the workstream branch does not make a worker's report the orchestrator's.
        self.git('branch', 'feat/inline', work)
        report.write_text(report.read_text().replace('## Implemented', 'branch: feat/inline\n## Implemented'))
        refused = self.cli('inline', '--accept', 'inline/01', code=1)
        assert ('inline/01: .scratch/inline/reports/01.md changed after inline/01/implementation-1 returned it'
                in refused.stderr), refused.stderr
        # A worker that returned the ticket blocked did not finish it.
        support.collected_attempt(self.root, 'inline', 'inline/01/implementation-2', report, head=work,
                                  status='blocked')
        refused = self.cli('inline', '--accept', 'inline/01', code=1)
        assert ('inline/01: inline/01/implementation-2 returned blocked, not a completed ticket'
                in refused.stderr), refused.stderr

    def commit_gitignore(self):
        # The dispatch convention: `.scratch/` and `.worktrees/` are ignored; `build.log` stands for build output.
        (self.root / '.gitignore').write_text('.scratch/\n.worktrees/\nbuild.log\n')
        self.git('add', '.gitignore')

    def record_measurement(self, command, baseline=100, direction='higher', metric='recall', **extra):
        entry = {'name': 'recall tool', 'command': command, 'metric': metric,
                 'baseline': baseline, 'direction': direction, **extra}
        (self.root / '.scratch/inline/measurements.json').write_text(json.dumps([entry]))

    def measured_ticket(self, command, extra='', tracked=None, edits=None, **entry):
        """inline/01 is finished on feat/inline, checked out in the main checkout, and its workstream records one measurement.

        `tracked` files are committed at the base; the ticket commit edits `edits`.
        """
        self.write_files(tracked)
        self.commit_gitignore()
        base = self.inline_start = self.commit('base')
        self.write_ticket('inline/01', 'implementing', extra=extra)
        self.git('switch', '-q', '-c', 'feat/inline')
        self.record_measurement(command, **entry)
        self.write_files(edits)
        self.write_report(base, 'feat/inline', [self.commit('ticket work')])
        return base

    def write_files(self, files):
        for name, text in (files or {}).items():
            if text is None:
                self.git('rm', '-q', name)
                continue
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            path = self.root / name
            path.write_bytes(text) if isinstance(text, bytes) else path.write_text(text)
            self.git('add', name)

    @contextmanager
    def gated_acceptance(self, slug, *args):
        """Wait for the evidence provider to start, then collect its result after the caller releases it."""
        command = [sys.executable, '-B', str(SCRIPT), '--repo', str(self.root), slug]
        with subprocess.Popen([*command, '--accept', f'{slug}/01', *args], text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as accepting:
            try:
                started = self.root / '.scratch/started'
                deadline = time.monotonic() + 5
                while not started.exists() and accepting.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(started.exists(), 'acceptance did not start its evidence check')
                yield command, accepting
            finally:
                (self.root / '.scratch/release').touch()
                try:
                    accepting.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    accepting.kill()
                    raise

    def test_accept_does_not_hold_the_ticket_during_measurement_or_publish_stale_evidence(self):
        self.measured_ticket('touch .scratch/started; while [ ! -e .scratch/release ]; do sleep 0.02; done; echo recall 100',
                             timeout_seconds=10)
        path, = self.root.glob('.scratch/inline/issues/01-*.md')
        with self.gated_acceptance('inline') as (command, accepting):
            changed = subprocess.run([*command, '--set', 'inline/01', 'status=blocked', 'blocker=reassigned'],
                                     capture_output=True, text=True, timeout=3)
            self.assertEqual(changed.returncode, 0, changed.stdout + changed.stderr)
            expected = path.read_bytes()
            (self.root / '.scratch/release').touch()
            stdout, stderr = accepting.communicate(timeout=5)
        self.assertEqual(accepting.returncode, 1, stdout + stderr)
        self.assertEqual(stderr, 'inline/01: ticket changed during --accept; reload and retry\n')
        self.assertEqual(path.read_bytes(), expected)
        self.cli('inline', '--accept', 'inline/01')
        accepted = front_matter.parse(path.read_text())
        self.assertEqual((accepted['status'], accepted['blocker'], accepted['accepted']),
                         ('blocked', 'reassigned', self.git('rev-parse', 'HEAD')))

    def test_accept_refuses_to_overwrite_newer_external_delivery_evidence(self):
        path = self.write_ticket('fx/01', 'implementing')
        support.research_fixture(self.root/'.scratch/fx', ['fx/01'])
        first, second = (f'https://github.com/o/r/pull/{n}' for n in (1, 2))
        with self.gh({first: ('MERGED', 'a' * 40), second: ('MERGED', 'b' * 40)}):
            fake_gh = self.root / 'bin/gh'
            source = fake_gh.read_text()
            pause = f"""
import sys, time
from pathlib import Path

if {first!r} in sys.argv:
    Path({str(self.root / '.scratch/started')!r}).touch()
    deadline = time.monotonic() + 10
    while not Path({str(self.root / '.scratch/release')!r}).exists() and time.monotonic() < deadline:
        time.sleep(0.02)
"""
            shebang, source = source.split('\n', 1)
            fake_gh.write_text(shebang + '\n' + pause + source)
            with self.gated_acceptance('fx', '--delivered-by', first) as (command, accepting):
                newer = subprocess.run([*command, '--accept', 'fx/01', '--delivered-by', second],
                                       capture_output=True, text=True, timeout=3)
                self.assertEqual(newer.returncode, 0, newer.stdout + newer.stderr)
                (self.root / '.scratch/release').touch()
                stdout, stderr = accepting.communicate(timeout=5)
            self.assertEqual(accepting.returncode, 1, stdout + stderr)
            self.assertEqual(stderr, 'fx/01: ticket changed during --accept; reload and retry\n')
            self.cli('fx', '--set', 'fx/01', 'status=done')
        fields = front_matter.parse(path.read_text())
        self.assertEqual((fields['status'], fields['delivered_by']), ('done', [second]))

    def test_a_failing_measurement_command_surfaces_through_the_board_blockers(self):
        self.measured_ticket('echo recall 100; exit 3', extra='worker: thread:builder-9\n')
        self.cli('inline', '--accept', 'inline/01', code=1)
        blockers = json.loads(self.cli('inline', '--blockers').stdout)['blockers']
        self.assertEqual(len(blockers), 1)
        self.assertEqual({key: blockers[0][key] for key in ('kind', 'command', 'exit', 'thread')},
                         {'kind': 'measurement', 'command': ['sh', '-c', 'echo recall 100; exit 3'], 'exit': 3,
                          'thread': 'thread:builder-9'})
        self.assertTrue(Path(blockers[0]['log']).read_text().startswith('recall 100'))
        # The passing control adds no failure.
        self.record_measurement('echo recall 100')
        self.cli('inline', '--accept', 'inline/01')
        self.assertEqual(len(json.loads(self.cli('inline', '--blockers').stdout)['blockers']), 1)

    def test_blockers_refuses_an_invalid_file(self):
        # Rule: --blockers prints only evidence the board schema accepts; a corrupt or invalid file exits nonzero
        # naming it, as --factory reports it, and an absent one is no blockers.
        reports = self.root / '.scratch/ws/reports'
        reports.mkdir(parents=True)
        self.assertEqual(json.loads(self.cli('ws', '--blockers').stdout), {'blockers': []})
        path = reports / 'blockers.json'
        blocker = {'kind': 'gate', 'command': ['make', 'test'], 'exit': 2, 'log': '/tmp/gate.log', 'thread': 't'}
        path.write_text(json.dumps({'blockers': [blocker]}))
        self.assertEqual(json.loads(self.cli('ws', '--blockers').stdout), {'blockers': [blocker]})
        no_thread = {key: value for key, value in blocker.items() if key != 'thread'}
        for name, text in (('corrupt', '{"blockers": ['), ('no thread', json.dumps({'blockers': [no_thread]})),
                           ('not an object', '[]')):
            with self.subTest(file=name):
                path.write_text(text)
                refused = self.cli('ws', '--blockers', code=1)
                self.assertEqual(refused.stdout, '')
                self.assertIn(str(path), refused.stderr)

    def test_factory_names_itself_when_a_worker_database_is_unreadable(self):
        reports = self.root / '.scratch/ws/reports'
        reports.mkdir(parents=True)
        (reports / 'workers.sqlite').write_bytes(b'not a database')
        result = self.cli('--factory')
        self.assertEqual(json.loads(result.stdout)['workstreams'][0]['workers'], [])
        self.assertTrue(result.stderr.startswith('next_tickets: workers.sqlite unreadable'), result.stderr)

    def test_factory_reads_all_workstreams_without_writes(self):
        # Rule: `--factory` lists every workstream's phase, owner, failing-gate blocker and live workers as
        # schema-valid JSON and writes nothing; the session-scoped panel query still shows only its own session's.
        scratch = self.root / '.scratch'
        support.run_card(scratch / 'alpha' / 'autopilot.md', phase='dispatch', session='S1')
        support.run_card(scratch / 'beta' / 'autopilot.md', phase='review', session='S2')
        (scratch / 'gamma' / 'issues').mkdir(parents=True)  # No card, binding, workers or blocker evidence.
        for name, pane, session in (('alpha', 'p1', 'S1'), ('beta', 'p2', 'S2')):
            (scratch / name / 'reports').mkdir(parents=True, exist_ok=True)
            (scratch / name / 'reports' / 'orchestrator.json').write_text(
                json.dumps({'owner': session, 'pane': pane, 'sessions': [session], 'autofix': False,
                            'heartbeat': '2026-12-18T00:00:00Z', 'revision': 1}))
        row = support.attempt_row(self.root, attempt='alpha/01/1', assignment='alpha/01', agent='builder',
                                  sessions=['S1'])
        support.write_attempts(scratch / 'alpha' / 'reports' / 'workers.sqlite', [row])
        blocker = {'kind': 'gate', 'command': ['make', 'test'], 'exit': 2, 'log': '/tmp/gate.log', 'thread': 'thread-1'}
        (scratch / 'alpha' / 'reports' / 'blockers.json').write_text(json.dumps({'blockers': [blocker]}))
        def files():
            return {str(path): path.read_bytes() for path in sorted(scratch.rglob('*')) if path.is_file()}
        before = files()
        found = json.loads(self.cli('--factory').stdout)
        self.assertEqual(files(), before)
        from jsonschema import Draft202012Validator
        Draft202012Validator(json.loads((support.ROOT / 'schemas/factory.schema.json').read_text())).validate(found)
        self.assertEqual(found, {'workstreams': [
            {'workstream': 'alpha', 'phase': 'dispatch', 'terminal': None,
             'owner': {'name': 'S1', 'sessions': ['S1'], 'pane': 'p1'}, 'blockers': [blocker], 'blockers_error': None,
             'workers': [{'assignment': 'alpha/01', 'agent': 'builder', 'waiting': None}]},
            {'workstream': 'beta', 'phase': 'review', 'terminal': None,
             'owner': {'name': 'S2', 'sessions': ['S2'], 'pane': 'p2'}, 'blockers': [], 'blockers_error': None, 'workers': []},
            {'workstream': 'gamma', 'phase': None, 'terminal': None, 'owner': None, 'blockers': [],
             'blockers_error': None, 'workers': []}]})
        panel = support.load_script('panel_state.py', 'panel_state_factory')
        self.assertEqual([path.name for path in panel.tied(self.root, 'S1')], ['alpha'])
        self.assertEqual([path.name for path in panel.tied(self.root, 'S2')], ['beta'])
        self.assertEqual(files(), before)

    def test_factory_preserves_a_wal_handoff_and_includes_committed_wal_rows(self):
        import sqlite3
        card = self.root / '.scratch/fx/autopilot.md'
        support.run_card(card, phase='dispatch', session='S1')
        support.research_fixture(card.parent,[])
        state = card.parent / 'reports/workers.sqlite'
        row = support.attempt_row(self.root, attempt='fx/01/1', assignment='fx/01', agent='builder', sessions=['S1'])
        support.write_attempts(state, [row])
        control = support.script('run_control.py')

        def snapshot(action):
            run = subprocess.run([sys.executable, str(control), action, str(card)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            return json.loads(run.stdout)

        writer = sqlite3.connect(state)
        try:
            writer.execute('PRAGMA journal_mode=wal')
            writer.execute('PRAGMA wal_autocheckpoint=0')
            writer.execute('UPDATE attempts SET data = json_set(data, "$.assignment", "fx/wal")')
            writer.commit()
            snapshot('pack')
            workers = json.loads(self.cli('--factory').stdout)['workstreams'][0]['workers']
            self.assertEqual([worker['assignment'] for worker in workers], ['fx/wal'])
            self.assertTrue(snapshot('verify')['ok'])
        finally:
            writer.close()
        snapshot('pack')
        workers = json.loads(self.cli('--factory').stdout)['workstreams'][0]['workers']
        self.assertEqual([worker['assignment'] for worker in workers], ['fx/wal'])
        self.assertTrue(snapshot('verify')['ok'])

    def test_a_metric_worse_than_its_baseline_refuses_acceptance_and_names_it(self):
        # A measured regression is a refusal even when the report and branch are structurally fine.
        self.measured_ticket('echo recall 83')
        refused = self.cli('inline', '--accept', 'inline/01', code=1).stderr
        assert refused == ("inline/01: measurement 'recall tool': recall is 83, worse than baseline 100 "
                           "(higher is better)\n"), refused
        for command in ('echo recall 100', 'echo recall 101.5'):
            self.record_measurement(command)
            assert 'carry the evidence' in self.cli('inline', '--accept', 'inline/01').stdout, command

    def test_a_metric_that_is_better_lower_is_worse_when_it_rises(self):
        self.measured_ticket('echo latency 120', baseline=100, direction='lower', metric='latency')
        refused = self.cli('inline', '--accept', 'inline/01', code=1).stderr
        assert refused == ("inline/01: measurement 'recall tool': latency is 120, worse than baseline 100 "
                           "(lower is better)\n"), refused
        for command in ('echo latency 100', 'echo latency 90'):
            self.record_measurement(command, direction='lower', metric='latency')
            assert 'carry the evidence' in self.cli('inline', '--accept', 'inline/01').stdout, command

    def test_a_metric_the_command_does_not_print_refuses_acceptance(self):
        # No `recall <number>` line means nothing was measured; a longer metric name or a comment is not that line.
        self.measured_ticket('true')
        for command in ('true', 'echo recall_t4 100', 'echo "# recall 100"'):
            self.record_measurement(command)
            refused = self.logless(self.refusal())
            assert refused == ("inline/01: measurement 'recall tool': recall has no value "
                               "(no `recall <number>` line in its output); baseline 100\n"), (command, refused)

    def test_a_metric_that_is_not_a_number_refuses_acceptance(self):
        # `nan` is the dangerous one: it compares false against every baseline, so it would read as no regression.
        self.measured_ticket('true')
        for text in ('high', 'nan', 'inf', '83%', '83 percent', ''):
            self.record_measurement(f'echo recall {text}')
            refused = self.logless(self.refusal())
            assert refused == (f"inline/01: measurement 'recall tool': recall is {text!r} (not a number); "
                               "baseline 100\n"), (text, refused)

    def test_a_measurement_command_that_fails_refuses_acceptance_even_after_printing_a_good_value(self):
        self.measured_ticket('true')
        for command, status in (('echo recall 100; exit 3', 3), ('no-such-measurement-tool-4f2a', 127)):
            self.record_measurement(command)
            refused = self.logless(self.refusal())
            assert refused == (f"inline/01: measurement 'recall tool': recall has no value "
                               f"(its command exited {status}); baseline 100\n"), (command, refused)

    def test_a_measurements_file_that_cannot_be_read_as_specified_refuses_acceptance(self):
        # An unreadable standing measurement is a gate that cannot run, never a pass.
        self.measured_ticket('true')
        path = self.root / '.scratch/inline/measurements.json'
        good = {'name': 'recall tool', 'command': 'echo recall 100', 'metric': 'recall',
                'baseline': 100, 'direction': 'higher'}
        reason = 'entry 1 needs a name, command, metric without spaces, numeric baseline and a direction of higher or lower'
        bad = [('not json', 'not valid JSON'), (json.dumps(good), 'not a JSON array of entries'),
               (json.dumps([1]), reason), (json.dumps([{k: v for k, v in good.items() if k != 'command'}]), reason)]
        bad += [(json.dumps([{**good, key: value}]), reason) for key, value in (
            ('baseline', '100'), ('baseline', True), ('baseline', float('nan')), ('direction', 'up'),
            ('metric', 'recall tool'), ('command', ''))]
        for text, why in bad:
            path.write_text(text)
            refused = self.cli('inline', '--accept', 'inline/01', code=1).stderr
            assert refused == f"inline/01: measurements.json is unusable: {why}\n", (text, refused)
        path.write_text(json.dumps([good]))
        self.cli('inline', '--accept', 'inline/01')

    def test_a_metric_name_with_a_comma_makes_the_measurements_file_unusable(self):
        # `allows:` separates its pairs with commas, so a metric holding one could never be excused.
        self.measured_ticket('echo recall,x 100', metric='recall,x')
        for metric in ('recall,x', ',recall', 'recall,'):
            self.record_measurement(f'echo {metric} 100', metric=metric)
            assert self.refusal() == ("inline/01: measurements.json is unusable: entry 1 needs a metric without a "
                                      "comma, which separates the pairs of allows:\n"), (metric, self.refusal())
        self.record_measurement('echo recall.x 100', metric='recall.x')
        self.cli('inline', '--accept', 'inline/01')

    def write_ledger(self, ticket='inline/01'):
        source = dict(actor='user', reference='owner-'+ticket)
        decision = dict(kind='decision', source=source, scope=['export'], evidence_ids=['A'],
                        question_id='Q', hinge_id='H', premise='owner tolerance', depends_on=[],
                        reopen_if='change', kill_if='withdrawn',
                        adjudication=dict(**source, rationale='approved', evidence_ids=['A']))
        choice = f'Allow {ticket} recall 80, recall tool, latency 130, latency tool, latency 80, recall_t4 80, recall 85'
        ledger = self.root / '.scratch/inline/ledger.md'
        ledger.parent.mkdir(parents=True, exist_ok=True)
        ledger.write_text('# inline: ledger\n\n| # | Decision | Hinge | Rejected |\n|---|---|---|---|\n'
                          '| A1 (agent) | Cut the fixture | the tool | none |\n'
                          f'| U3 (user) | {choice} | {json.dumps(decision)} | keep 100 |\n'
                          '| U12 (user) | Keep the recall tool | quoted | drop it |\n')

        control = nt.run_control
        card = ledger.parent/'autopilot.md'
        if not card.exists():
            support.run_card(card, **{'intent-thread':'host-1'})
            control.adopt(card, 'confirmed')
        origin = dict(thread='host-1', run='test', item=source['reference'], origin='web')
        with patch.object(control.human_intent, 'human_turn', return_value=origin):
            control.authorize_allowance(card, 'U3')

    def test_research_failure_withdraws_and_blocks_done(self):
        self.measured_ticket('echo recall 100')
        self.cli('inline','--accept','inline/01')
        root = self.root/'.scratch/inline'
        support.block_research(root)
        for args in [('--set','inline/01','status=done'),('--accept','inline/01')]:
            self.assertIn('Q99',self.cli('inline',*args,code=1).stderr)
        self.assertNotIn('accepted:',next((root/'issues').glob('*.md')).read_text())

    def test_invented_owner_source(self):
        self.write_ledger()
        self.measured_ticket('echo recall 83', extra='allows: recall 80\nallows_source: U3\n')
        path = self.root/'.scratch/inline/ledger.md'
        path.write_text(path.read_text().replace('owner-inline/01', 'nonexistent'))
        self.assertIn('owner decision', self.refusal())

    def test_a_cited_allowance_accepts_a_regression_up_to_its_bound_and_no_further(self):
        # `allows` is the worst value the ticket tolerates, inclusive, in the metric's own direction.
        self.write_ledger()
        self.measured_ticket('echo recall 83', extra='allows: recall 80\nallows_source: U3\n')
        accepted = self.cli('inline', '--accept', 'inline/01').stdout
        assert accepted == ("inline/01: measurement 'recall tool': recall is 83, worse than baseline 100; "
                            "allowed down to 80 by ledger row U3\n"
                            "inline/01: report and branch carry the evidence; judge the content now\n"), accepted
        self.record_measurement('echo recall 80')
        self.cli('inline', '--accept', 'inline/01')
        self.record_measurement('echo recall 79')
        refused = self.cli('inline', '--accept', 'inline/01', code=1).stderr
        assert refused == ("inline/01: measurement 'recall tool': recall is 79, worse than baseline 100 "
                           "and past the bound 80 that ledger row U3 allows\n"), refused
        self.write_ticket('inline/01', 'implementing', extra='allows: latency 130\nallows_source: U3\n')
        self.record_measurement('echo latency 130', direction='lower', metric='latency')
        assert 'allowed up to 130' in self.cli('inline', '--accept', 'inline/01').stdout
        self.record_measurement('echo latency 131', direction='lower', metric='latency')
        assert 'past the bound 130' in self.cli('inline', '--accept', 'inline/01', code=1).stderr

    def test_an_allowance_covers_only_the_metric_it_names(self):
        self.write_ledger()
        self.measured_ticket('echo recall 83')
        for allows in ('latency 80', 'recall_t4 80'):
            self.write_ticket('inline/01', 'implementing', extra=f'allows: {allows}\nallows_source: U3\n')
            refused = self.cli('inline', '--accept', 'inline/01', code=1).stderr
            assert refused == ("inline/01: measurement 'recall tool': recall is 83, worse than baseline 100 "
                               "(higher is better)\n"), (allows, refused)

    def test_an_allowance_may_excuse_several_metrics_each_pair_only_its_own(self):
        # Rule: `allows:` takes comma-separated `<metric> <bound>` or `<metric> tool` pairs under one source.
        self.write_ledger()
        self.measured_ticket('echo recall 83', tracked={'measure.sh': 'echo recall 83\n'},
                             edits={'measure.sh': 'echo recall 83 # edited\n'})
        entries = [{'name': 'recall tool', 'command': 'echo recall 83', 'metric': 'recall', 'baseline': 100,
                    'direction': 'higher', 'paths': ['measure.sh']},
                   {'name': 'latency tool', 'command': 'echo latency 120', 'metric': 'latency', 'baseline': 100,
                    'direction': 'lower'}]
        (self.root / '.scratch/inline/measurements.json').write_text(json.dumps(entries))
        allow = lambda value: self.write_ticket('inline/01', 'implementing', extra=f'allows: {value}\nallows_source: U3\n')
        allow('recall tool, latency 130')
        refused = self.refusal()
        assert refused == ("inline/01: measurement 'recall tool': recall is 83, worse than baseline 100 "
                           "(higher is better)\n"), refused
        entries[0]['paths'] = []
        (self.root / '.scratch/inline/measurements.json').write_text(json.dumps(entries))
        allow('recall 80,latency 130')
        accepted = self.cli('inline', '--accept', 'inline/01').stdout
        assert accepted == ("inline/01: measurement 'recall tool': recall is 83, worse than baseline 100; "
                            "allowed down to 80 by ledger row U3\n"
                            "inline/01: measurement 'latency tool': latency is 120, worse than baseline 100; "
                            "allowed up to 130 by ledger row U3\n"
                            "inline/01: report and branch carry the evidence; judge the content now\n"), accepted
        allow('latency 130, recall 85')
        refused = self.refusal()
        assert refused == ("inline/01: measurement 'recall tool': recall is 83, worse than baseline 100 "
                           "and past the bound 85 that ledger row U3 allows\n"), refused
        allow('recall 80')
        refused = self.refusal()
        assert refused == ("inline/01: measurement 'latency tool': latency is 120, worse than baseline 100 "
                           "(lower is better)\n"), refused
        entries[0]['paths'] = ['measure.sh']
        entries[0]['command'] = 'echo recall 100'
        (self.root / '.scratch/inline/measurements.json').write_text(json.dumps(entries))
        allow('latency tool, recall 80')
        refused = self.refusal()
        assert refused == ("inline/01: measurement 'recall tool': the ticket changed what measures recall (measure.sh); "
                           "that needs allows: recall tool citing a ledger row\n"), refused
        allow('latency 130, recall tool')
        accepted = self.cli('inline', '--accept', 'inline/01').stdout
        assert accepted == ("inline/01: measurement 'recall tool': tool change (measure.sh) allowed by ledger row U3\n"
                            "inline/01: measurement 'latency tool': latency is 120, worse than baseline 100; "
                            "allowed up to 130 by ledger row U3\n"
                            "inline/01: report and branch carry the evidence; judge the content now\n"), accepted

    def test_an_allowance_naming_a_metric_twice_or_holding_an_empty_or_malformed_pair_is_refused(self):
        self.write_ledger()
        self.measured_ticket('echo recall 100')
        for value in ('recall 80,', ',recall 80', 'recall 80,,latency 130', 'recall 80, ', 'recall 80, latency',
                      'recall 80 latency 130', 'recall 80; latency 130', 'recall 80, latency high', ','):
            self.write_ticket('inline/01', 'implementing', extra=f'allows: {value}\nallows_source: U3\n')
            assert self.refusal() == (f"inline/01: allows {value.strip()!r} must read `<metric> <number>` or "
                                      "`<metric> tool`\n"), (value, self.refusal())
        for value in ('recall 80, recall tool', 'recall 80, latency 130, recall 90'):
            self.write_ticket('inline/01', 'implementing', extra=f'allows: {value}\nallows_source: U3\n')
            assert self.refusal() == f"inline/01: allows {value!r} names recall more than once\n", \
                (value, self.refusal())

    def refusal(self, ticket='inline/01'):
        return self.cli('inline', '--accept', ticket, code=1).stderr

    def logless(self, refused):
        """A refusal without its `; log <path>)` pointer, after checking that the log it points to exists."""
        pointer = re.search(r'; log (\S+)\)', refused)
        assert pointer and Path(pointer[1]).is_file(), refused
        return refused.replace(pointer[0], ')')

    def test_an_allowance_without_a_citation_is_refused(self):
        # The ticket author cannot excuse a regression alone; the authority is a recorded ledger row.
        self.write_ledger()
        expected = "inline/01: allows: recall 80 needs allows_source naming a row of .scratch/inline/ledger.md\n"
        self.measured_ticket('echo recall 83', extra='allows: recall 80\n')
        assert self.refusal() == expected, self.refusal()
        self.write_ticket('inline/01', 'implementing', extra='allows: recall 80\nallows_source:\n')
        assert self.refusal() == expected, self.refusal()
        self.record_measurement('echo recall 100')  # an uncited allowance is refused even when no regression needs it
        assert self.refusal() == expected, self.refusal()

    def test_an_allowance_citing_a_row_the_ledger_does_not_have_is_refused(self):
        # Only a row id (the first cell of a ledger table row) is a citation: not a prefix, a header or a missing file.
        self.measured_ticket('echo recall 83', extra='allows: recall 80\nallows_source: U3\n')
        expected = "inline/01: allows_source {} is not a row of .scratch/inline/ledger.md\n"
        assert self.cli('inline', '--accept', 'inline/01', code=1, research=False).stderr == expected.format('U3')
        self.write_ledger()
        self.cli('inline', '--accept', 'inline/01')
        for cited in ('U9', 'U', 'U1', 'U30', 'u3', '#', '---', 'Decision', 'A1)'):
            self.write_ticket('inline/01', 'implementing', extra=f'allows: recall 80\nallows_source: {cited}\n')
            assert self.refusal() == expected.format(cited), (cited, self.refusal())
        self.write_ticket('inline/01', 'implementing', extra='allows: recall 80\nallows_source: A1\n')
        assert 'owner decision' in self.refusal()
        for allows in ('recall 79', 'other tool'):
            self.write_ticket('inline/01', 'implementing', extra=f'allows: {allows}\nallows_source: U3\n')
            assert 'owner decision' in self.refusal()
        self.write_ledger('inline/02')
        self.write_ticket('inline/01', 'implementing', extra='allows: recall 80\nallows_source: U3\n')
        assert 'owner decision' in self.refusal()

    def test_an_allowance_that_does_not_read_metric_then_numeric_bound_is_refused(self):
        self.write_ledger()
        self.measured_ticket('echo recall 100')
        for value in ('recall', 'recall high', 'recall 80 90', 'recall nan', ''):
            self.write_ticket('inline/01', 'implementing', extra=f'allows: {value}\nallows_source: U3\n')
            assert self.refusal() == (f"inline/01: allows {value!r} must read `<metric> <number>` or `<metric> tool`\n"), \
                (value, self.refusal())

    def test_a_workstream_without_a_measurements_file_accepts_exactly_as_before(self):
        # No file, no gate: another workstream's file and this ticket's own `allows` line change nothing here.
        self.measured_ticket('echo recall 1', extra='allows: recall 80\n')
        (self.root / '.scratch/inline/measurements.json').rename(self.root / '.scratch/inline/measurements.old')
        other = self.root / '.scratch/other/measurements.json'
        other.parent.mkdir(parents=True)
        other.write_text(json.dumps([{'name': 'x', 'command': 'exit 1', 'metric': 'recall',
                                      'baseline': 100, 'direction': 'higher'}]))
        accepted = self.cli('inline', '--accept', 'inline/01').stdout
        assert accepted == "inline/01: report and branch carry the evidence; judge the content now\n", accepted

    def test_a_measurement_that_outruns_its_timeout_is_killed_with_its_children_and_refused(self):
        # The shell is not the only process to stop: a child it started must not outlive the refusal.
        scratch = Path(tempfile.mkdtemp(prefix='zloop-pid-'))
        self.addCleanup(shutil.rmtree, scratch, True)
        pidfile = scratch / 'pid'
        self.measured_ticket(f'sleep 15 >/dev/null 2>&1 & echo $! > {shlex.quote(str(pidfile))}; wait', timeout_seconds=1)
        started = time.monotonic()
        refused = self.logless(self.refusal())
        assert time.monotonic() - started < 10, 'acceptance waited for the command'
        assert refused == ("inline/01: measurement 'recall tool': recall has no value "
                           "(its command timed out after 1 s); baseline 100\n"), refused
        child = int(pidfile.read_text())
        for _ in range(50):
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                return
            time.sleep(0.1)
        os.kill(child, signal.SIGKILL)
        self.fail(f'the timed-out measurement left its child {child} running')

    def test_a_timeout_that_is_not_a_positive_number_makes_the_measurements_file_unusable(self):
        self.measured_ticket('echo recall 100')
        for value in (0, -1, '5', True, float('nan'), float('inf')):
            self.record_measurement('echo recall 100', timeout_seconds=value)
            assert self.refusal() == ("inline/01: measurements.json is unusable: "
                                      "entry 1 needs timeout_seconds to be a positive number\n"), (value, self.refusal())
        self.record_measurement('echo recall 100', timeout_seconds=0.5)
        self.cli('inline', '--accept', 'inline/01')

    def test_a_measurement_without_timeout_seconds_runs_under_the_ten_minute_default(self):
        seen = []

        def run(command, **kwargs):
            seen.append(command[command.index('--timeout') + 1])
            return subprocess.CompletedProcess(command, 0, stdout='{"timed_out": false, "exit_code": 0}')
        log = self.root / 'measure.log'
        log.write_text('recall 100\n')
        with patch.object(nt.subprocess, 'run', run):
            assert nt.measure({'command': 'true', 'metric': 'recall'}, self.root, log) == (100, '100')
        assert seen == ['600'], seen

    def test_a_ticket_worktree_with_uncommitted_changes_is_refused_naming_them(self):
        # The committed head regresses (83); an uncommitted edit would hide that, so the measurement would not be of the head.
        self.ticket_worktree(83)
        worktree = self.root / '.worktrees/inline-01'
        dirty = "inline/01: branch inline/task has uncommitted changes ({}); a measurement of it would not be of the ticket head\n"
        (worktree / 'score.txt').write_text('100\n')
        assert self.refusal() == dirty.format('score.txt'), self.refusal()
        self.git('-C', str(worktree), 'add', 'score.txt')
        assert self.refusal() == dirty.format('score.txt'), self.refusal()
        (worktree / 'notes.txt').write_text('scratch\n')
        assert self.refusal() == dirty.format('notes.txt, score.txt'), self.refusal()
        self.git('-C', str(worktree), 'reset', '-q', '--hard')
        assert self.refusal() == dirty.format('notes.txt'), self.refusal()
        (worktree / 'notes.txt').unlink()
        (worktree / 'build.log').write_text('ignored build output\n')
        assert self.refusal() == ("inline/01: measurement 'recall tool': recall is 83, worse than baseline 100 "
                                  "(higher is better)\n"), self.refusal()

    def test_a_main_checkout_holding_the_ticket_branch_with_a_stray_file_is_refused(self):
        self.measured_ticket('echo recall 100')
        self.cli('inline', '--accept', 'inline/01')
        (self.root / 'stray.txt').write_text('left behind\n')
        assert self.refusal() == ("inline/01: branch feat/inline has uncommitted changes (stray.txt); "
                                  "a measurement of it would not be of the ticket head\n"), self.refusal()

    def test_a_worktree_whose_git_status_cannot_be_read_is_refused(self):
        self.ticket_worktree(100)
        self.cli('inline', '--accept', 'inline/01')
        (self.root / '.worktrees/inline-01/.git').write_text('gitdir: /nonexistent\n')
        refused = self.refusal()
        assert refused.startswith("inline/01: branch inline/task has a worktree whose git status cannot be read: "), refused

    def test_a_metric_printed_on_more_than_one_line_is_refused_naming_it(self):
        # A later line must not quietly override or hide an earlier one.
        self.measured_ticket('true')
        for command in ("printf 'recall 100\\nrecall 83\\n'", "printf 'recall 100\\nrecall 100\\n'"):
            self.record_measurement(command)
            refused = self.logless(self.refusal())
            assert refused == ("inline/01: measurement 'recall tool': recall has no single value "
                               "(printed on 2 lines); baseline 100\n"), (command, refused)
        self.record_measurement("printf 'latency 5\\nlatency 6\\nrecall 100\\n'")
        self.cli('inline', '--accept', 'inline/01')

    def test_a_refusal_points_to_a_retained_log_holding_both_streams_and_each_run_keeps_its_own(self):
        self.measured_ticket('echo recall 100; echo diagnostic >&2; exit 3')
        head = self.git('rev-parse', 'feat/inline')
        evidence = Path(self.root).resolve() / '.scratch/inline/reports/evidence/01'
        refused = self.refusal()
        assert refused == (f"inline/01: measurement 'recall tool': recall has no value (its command exited 3; "
                           f"log {evidence}/accept-1/{head}/1.log); baseline 100\n"), refused
        assert (evidence / f'accept-1/{head}/1.log').read_text() == 'recall 100\ndiagnostic\n'
        self.refusal()
        assert (evidence / f'accept-1/{head}/1.log').is_file() and (evidence / f'accept-2/{head}/1.log').is_file()

    def test_a_measurement_cannot_read_the_callers_input(self):
        # The command would read 83 from the caller's stdin and report a regression; it must see no input.
        self.measured_ticket('read x; echo recall ${x:-100}')
        accepted = self.cli('inline', '--accept', 'inline/01', input='83\n').stdout
        assert 'carry the evidence' in accepted, accepted

    def test_output_that_is_not_utf8_cannot_crash_acceptance(self):
        self.measured_ticket("printf '\\377\\376 noise\\nrecall 100\\n'")
        self.cli('inline', '--accept', 'inline/01')
        self.record_measurement("printf '\\377\\376 noise\\nrecall 83\\n'")
        assert 'recall is 83, worse than baseline 100' in self.refusal()

    def test_a_child_that_escapes_the_process_group_and_holds_stdout_cannot_stall_acceptance(self):
        scratch = Path(tempfile.mkdtemp(prefix='zloop-pid-'))
        self.addCleanup(shutil.rmtree, scratch, True)
        pidfile = scratch / 'pid'
        child = ('import subprocess, sys; from pathlib import Path; '
                 'p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"], start_new_session=True); '
                 f'Path({str(pidfile)!r}).write_text(str(p.pid))')
        spawn = f'{shlex.quote(sys.executable)} -c {shlex.quote(child)}'

        def stop_child():
            if pidfile.exists():
                try:
                    os.kill(int(pidfile.read_text()), signal.SIGKILL)
                except ProcessLookupError:
                    pass
        self.addCleanup(stop_child)
        # The command's clock starts before its interpreter does; the timeout leaves a loaded machine time to spawn the child.
        self.measured_ticket(f'{spawn}; sleep 30', timeout_seconds=4)
        # Waiting for the escaped child would take its 20 s; 15 s leaves a loaded machine room without hiding that.
        started = time.monotonic()
        refused = self.refusal()
        assert time.monotonic() - started < 15, 'acceptance waited for the escaped child'
        assert self.logless(refused) == ("inline/01: measurement 'recall tool': recall has no value "
                                         "(its command timed out after 4 s); baseline 100\n"), refused
        support.wait_until(pidfile.exists, 'the escaped child recorded its pid')
        stop_child()
        pidfile.unlink()
        self.record_measurement(f'{spawn}; echo recall 100')  # exits at once, its child still holds stdout
        started = time.monotonic()
        self.cli('inline', '--accept', 'inline/01')
        assert time.monotonic() - started < 15, 'acceptance waited for the escaped child'

    def test_a_command_that_leaves_a_process_behind_is_refused(self):
        self.measured_ticket('sleep 30 >/dev/null 2>&1 & echo recall 100')
        started = time.monotonic()
        refused = self.logless(self.refusal())
        assert time.monotonic() - started < 15, 'acceptance waited for the leftover process'
        assert refused == ("inline/01: measurement 'recall tool': recall has no value "
                           "(its command exited 125); baseline 100\n"), refused

    def test_evidence_that_cannot_be_kept_refuses_acceptance(self):
        self.measured_ticket('echo recall 100')
        reports = self.root / '.scratch/inline/reports'
        (reports / 'evidence').write_text('a file where the evidence directory goes\n')
        refused = self.cli('inline', '--accept', 'inline/01', code=1, research=False).stderr
        assert refused.startswith("inline/01: cannot keep the measurement evidence: "), refused

    def test_a_ticket_that_changes_the_paths_its_measurement_lists_is_refused_naming_them(self):
        # A builder must not edit measure.sh or its fixtures to print the baseline; only files in base..head count.
        others = ['tools/fixtures/a.txt', 'tools2/b.txt', 'src.txt']
        self.measured_ticket('sh measure.sh', paths=['measure.sh'],
                             tracked={'measure.sh': 'echo recall 100\n', 'untouched.txt': 'x\n', 'moved.sh': 'same\n',
                                      **{n: 'x\n' for n in others}},
                             edits={'measure.sh': 'echo recall 100 # edited\n', 'moved.sh': None, 'elsewhere.sh': 'same\n',
                                    **{n: 'edited\n' for n in others}})
        refused = ("inline/01: measurement 'recall tool': the ticket changed what measures recall ({}); "
                   "that needs allows: recall tool citing a ledger row\n")
        for paths, touched in ((['measure.sh'], 'measure.sh'), (['tools'], 'tools/fixtures/a.txt'),
                               (['tools/'], 'tools/fixtures/a.txt'), (['tools2/b.txt'], 'tools2/b.txt'),
                               (['tools/fixtures/a.txt', 'measure.sh'], 'measure.sh, tools/fixtures/a.txt'),
                               (['moved.sh'], 'moved.sh'),  # a rename is a change of the old path too
                               (['./measure.sh'], 'measure.sh'), (['measure.sh/.'], 'measure.sh'),
                               (['tools//fixtures'], 'tools/fixtures/a.txt'),
                               (['./tools/./fixtures/.'], 'tools/fixtures/a.txt')):  # git's spelling is what matches
            self.record_measurement('sh measure.sh', paths=paths)
            assert self.refusal() == refused.format(touched), (paths, self.refusal())
        for paths in ([], ['untouched.txt'], ['too'], ['tool'], ['src']):   # a prefix of a name is not the path
            self.record_measurement('sh measure.sh', paths=paths)
            self.cli('inline', '--accept', 'inline/01')

    def test_a_cited_tool_allowance_lets_the_ticket_change_the_paths_of_its_metric_only(self):
        self.write_ledger()
        edits = {'measure.sh': 'echo recall 100 # edited\n'}
        self.measured_ticket('sh measure.sh', paths=['measure.sh'], tracked={'measure.sh': 'echo recall 100\n'}, edits=edits,
                             extra='allows: recall tool\nallows_source: U3\n')
        accepted = self.cli('inline', '--accept', 'inline/01').stdout
        assert accepted == ("inline/01: measurement 'recall tool': tool change (measure.sh) allowed by ledger row U3\n"
                            "inline/01: report and branch carry the evidence; judge the content now\n"), accepted
        refused = ("inline/01: measurement 'recall tool': the ticket changed what measures recall (measure.sh); "
                   "that needs allows: recall tool citing a ledger row\n")
        for allows in ('latency tool', 'recall 80'):   # another metric, or a value bound: neither covers the tool
            self.write_ticket('inline/01', 'implementing', extra=f'allows: {allows}\nallows_source: U3\n')
            assert self.refusal() == refused, (allows, self.refusal())
        self.write_ticket('inline/01', 'implementing', extra='allows: recall tool\n')
        assert 'needs allows_source' in self.refusal()
        self.write_ticket('inline/01', 'implementing', extra='allows: recall tool\nallows_source: U9\n')
        assert 'U9 is not a row' in self.refusal()

    def test_a_paths_list_that_could_never_match_a_changed_file_makes_the_measurements_file_unusable(self):
        self.measured_ticket('echo recall 100')
        for value in ('measure.sh', [''], [1], ['/etc/passwd'], ['../x'], ['a/../b'], [['x']], ['.'], ['./'], ['./../x'], ['tools/..']):
            self.record_measurement('echo recall 100', paths=value)
            assert self.refusal() == ("inline/01: measurements.json is unusable: entry 1 needs paths to be a list "
                                      "of relative paths inside the project\n"), (value, self.refusal())
        self.record_measurement('echo recall 100', paths=['tools/', 'measure.sh'])
        self.cli('inline', '--accept', 'inline/01')

    def forked_ticket(self, workstream=True):
        """inline/01 in `.worktrees/inline-01`; its builder commits an edit of a listed path, then names that commit as `base:`.

        With `workstream`, feat/inline already holds a prior ticket's edit of measure.sh and the ticket forks from it.
        """
        self.write_ticket('inline/01', 'implementing')
        self.write_files({'measure.sh': 'echo recall 100\n', 'tools/fixture.txt': 'x\n'})
        self.commit_gitignore()
        self.commit('base')
        if workstream:
            self.git('switch', '-q', '-c', 'feat/inline')
            self.write_files({'measure.sh': 'echo recall 100 # an earlier ticket\n'})
            self.commit('prior ticket on the workstream branch')
            self.git('switch', '-q', 'main')
        worktree = self.root / '.worktrees/inline-01'
        self.git('worktree', 'add', '-q', '-b', 'inline/task', str(worktree), 'feat/inline' if workstream else 'main')
        commit = ['-C', str(worktree), '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty']
        (worktree / 'tools/fixture.txt').write_text('edited so that the tool reads differently\n')
        self.git('-C', str(worktree), 'add', 'tools/fixture.txt')
        self.git(*commit, '-m', 'the edit')
        moved = self.git('-C', str(worktree), 'rev-parse', 'HEAD')
        self.git(*commit, '-m', 'later work')
        work = self.git('-C', str(worktree), 'rev-parse', 'HEAD')
        self.record_measurement('sh measure.sh', paths=['measure.sh', 'tools/fixture.txt'])
        self.write_report(moved, 'inline/task', [work])

    def test_a_moved_base_cannot_hide_a_tool_edit_and_earlier_workstream_work_is_not_the_tickets_change(self):
        self.forked_ticket()
        assert self.refusal() == ("inline/01: measurement 'recall tool': the ticket changed what measures recall "
                                  "(tools/fixture.txt); that needs allows: recall tool citing a ledger row\n"), self.refusal()

    def test_without_a_workstream_branch_the_merge_base_with_main_catches_a_moved_base(self):
        self.forked_ticket(workstream=False)
        assert self.refusal() == ("inline/01: measurement 'recall tool': the ticket changed what measures recall "
                                  "(tools/fixture.txt); that needs allows: recall tool citing a ledger row\n"), self.refusal()

    def test_a_ticket_with_no_workstream_branch_or_main_to_compare_with_is_refused(self):
        self.forked_ticket(workstream=False)
        self.refresh_research('inline')
        self.git('branch', '-m', 'main', 'trunk')
        assert self.refusal() == ("inline/01: no workstream branch (feat/inline) or main exists to compare "
                                  "inline/task with\n"), self.refusal()

    def test_a_delegated_ticket_is_not_blamed_for_an_integrated_tool_change_it_merged_in(self):
        self.write_ticket('inline/01', 'implementing')
        self.write_files({'measure.sh': 'echo recall 100\n', 'src.txt': 'x\n'})
        self.commit_gitignore()
        self.commit('base')
        self.git('switch', '-q', '-c', 'feat/inline')
        fork = self.git('rev-parse', 'HEAD')
        worktree = self.root / '.worktrees/inline-01'
        self.git('worktree', 'add', '-q', '-b', 'inline/task', str(worktree), 'feat/inline')
        self.write_files({'measure.sh': 'echo recall 100 # an earlier ticket, allowed and integrated\n'})
        self.commit('earlier ticket lands on the workstream branch')
        self.git('switch', '-q', 'main')
        git = ['-C', str(worktree), '-c', 'user.name=t', '-c', 'user.email=t@t']
        self.git(*git, 'merge', '-q', '--no-edit', 'feat/inline')   # the merge dispatch makes before a restart
        (worktree / 'src.txt').write_text('the ticket work\n')
        self.git(*git, 'commit', '-q', '-am', 'ticket work')
        self.record_measurement('sh measure.sh', paths=['measure.sh'])
        self.write_report(fork, 'inline/task', [self.git('-C', str(worktree), 'rev-parse', 'HEAD')])
        assert 'carry the evidence' in self.cli('inline', '--accept', 'inline/01').stdout

    def test_an_inline_ticket_is_compared_from_its_recorded_start_not_from_the_reports_base(self):
        # Rule: on the workstream branch itself the diff runs from the `start:` recorded when the ticket moved into
        # implementing; a base: moved past a tool edit hides nothing, and an earlier ticket's edit is not this one's.
        self.write_ticket('inline/01')
        self.write_files({'measure.sh': 'echo recall 100\n', 'src.txt': 'x\n'})
        self.commit_gitignore()
        base = self.commit('base')
        self.git('switch', '-q', '-c', 'feat/inline')
        self.write_files({'measure.sh': 'echo recall 100 # an earlier ticket\n'})
        self.commit('an earlier ticket on the workstream branch')
        self.cli('inline', '--set', 'inline/01', 'status=implementing')
        self.write_files({'src.txt': 'the ticket work\n'})
        work = self.commit('ticket work')
        self.record_measurement('sh measure.sh', paths=['measure.sh'])
        self.write_report(base, 'feat/inline', [work])
        self.refresh_research('inline')
        accepted = self.cli('inline', '--accept', 'inline/01').stdout
        assert accepted == "inline/01: report and branch carry the evidence; judge the content now\n", accepted
        self.write_files({'measure.sh': 'echo recall 100 # this ticket\n'})
        moved = self.commit('the ticket edits the tool')
        self.write_report(moved, 'feat/inline', [self.commit('later work')])
        assert self.refusal() == ("inline/01: measurement 'recall tool': the ticket changed what measures recall "
                                  "(measure.sh); that needs allows: recall tool citing a ledger row\n"), self.refusal()

    def test_an_inline_ticket_without_a_start_on_its_branch_is_refused_naming_the_fix(self):
        # Rule: no `start:`, or one the workstream branch does not contain, leaves nothing to compare from.
        self.write_ticket('inline/01', 'implementing')
        self.commit_gitignore()
        base = self.commit('base')
        self.git('switch', '-q', '-c', 'side')
        aside = self.commit('never on the workstream branch')
        self.git('switch', '-q', '-c', 'feat/inline', base)
        self.record_measurement('echo recall 100', paths=['measure.sh'])
        self.write_report(base, 'feat/inline', [self.commit('ticket work')])
        assert self.refusal() == ("inline/01: an inline ticket is compared from its start:, and it has none; record "
                                  "the workstream branch commit it started from with --set inline/01 start=<sha>\n"), \
            self.refusal()
        for start in (aside, 'abc', '-h', 'f' * 40):
            self.write_ticket('inline/01', 'implementing', extra=f'start: {start}\n')
            assert self.refusal() == (f"inline/01: start: {start} is not an ancestor of feat/inline; delete that line "
                                      "from the ticket, then record the workstream branch commit it started from with "
                                      "--set inline/01 start=<sha>\n"), (start, self.refusal())
        self.write_ticket('inline/01', 'implementing', extra=f'start: {base}\n')
        self.cli('inline', '--accept', 'inline/01')

    def test_an_inline_ticket_lists_a_commit_past_its_start(self):
        # A start recorded after the ticket's own commits would hide them, so --accept needs a commit
        # listed under ## Implemented that is past start on the workstream branch.
        self.write_ticket('inline/01')
        self.write_files({'measure.sh': 'echo recall 100\n'})
        self.commit_gitignore()
        base = self.commit('base')
        self.git('switch', '-q', '-c', 'feat/inline')
        self.cli('inline', '--set', 'inline/01', 'status=implementing')
        self.write_files({'measure.sh': 'echo recall 100 # this ticket\n'})
        work = self.commit('the ticket edits the tool')
        self.record_measurement('sh measure.sh', paths=['measure.sh'])
        self.write_report(base, 'feat/inline', [work])
        assert self.refusal() == ("inline/01: measurement 'recall tool': the ticket changed what measures recall "
                                  "(measure.sh); that needs allows: recall tool citing a ledger row\n"), self.refusal()
        path = self.root / '.scratch/inline/issues/01-task.md'
        path.write_text(re.sub(r'^start: .*$', f'start: {work}', path.read_text(), flags=re.M))
        hidden = (f"inline/01: no commit listed under ## Implemented is past start: {work} on feat/inline; a start "
                  "recorded after the ticket's commits would hide them\n")
        assert self.refusal() == hidden, self.refusal()
        later = self.commit('later work, not listed')
        assert self.refusal() == hidden, self.refusal()
        self.write_report(base, 'feat/inline', [work, later])
        self.refresh_research('inline')
        self.cli('inline', '--accept', 'inline/01')

    def write_stacked_ticket(self, number, stem, blocked='', **fields):
        """inline/<number>, implementing, in a file titled `stem`: its default branch is inline/<stem>."""
        return support.ticket_file(self.root, f'inline/{number}', 'implementing', blocked_by=blocked, **fields,
                                   path=self.root / f'.scratch/inline/issues/{number}-{stem}.md')

    def stacked_tickets(self):
        """inline/01 (A) edits measure.sh on its branch; inline/02 (B), blocked by A, forks from A's head and edits src.txt.

        Both forks start from feat/inline, which holds neither change. Returns (A's worktree, B's worktree).
        """
        self.write_stacked_ticket('01', 'first-change')
        self.write_stacked_ticket('02', 'second-change', touches='docs', blocked='inline/01')
        self.write_files({'measure.sh': 'echo recall 100\n', 'src.txt': 'x\n'})
        self.commit_gitignore()
        self.commit('base')
        self.git('branch', 'feat/inline')
        fork = self.git('rev-parse', 'HEAD')
        a, b = self.root / '.worktrees/inline-01', self.root / '.worktrees/inline-02'
        self.git('worktree', 'add', '-q', '-b', 'inline/first-change', str(a), 'feat/inline')
        self.worktree_commit(a, {'measure.sh': 'echo recall 100 # A changes the tool\n'}, 'A: tool change')
        self.write_report(fork, 'inline/first-change', [self.git('-C', str(a), 'rev-parse', 'HEAD')])
        self.git('worktree', 'add', '-q', '-b', 'inline/second-change', str(b), 'inline/first-change')
        a_head = self.git('-C', str(a), 'rev-parse', 'HEAD')
        self.worktree_commit(b, {'src.txt': 'B work\n'}, 'B: its own work')
        self.write_report(a_head, 'inline/second-change', [self.git('-C', str(b), 'rev-parse', 'HEAD')], number='02')
        self.record_measurement('sh measure.sh', paths=['measure.sh'])
        return a, b

    def worktree_commit(self, worktree, files, message):
        for name, text in files.items():
            (worktree / name).write_text(text)
        self.git('-C', str(worktree), 'add', *files)
        self.git('-C', str(worktree), '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '-m', message)
        return self.git('-C', str(worktree), 'rev-parse', 'HEAD')

    def test_an_acceptance_reads_its_ticket_head_only_at_its_start_and_end(self):
        # Rule: --accept reads the ticket's head when it starts and again at its end; the measurement and the stacked
        # dependencies use that head and the branch listing, and one rev-list both counts the commits past base and
        # shows base an ancestor.
        self.stacked_tickets()
        support.research_fixture(self.root/'.scratch/inline', ['inline/01','inline/02'])
        board = support.load_script('next_tickets.py', 'next_tickets_accept_reads')
        head = self.git('rev-parse', 'inline/second-change')
        with patch.object(subprocess, 'run', wraps=subprocess.run) as run, patch('builtins.print'), \
                self.assertRaises(SystemExit) as exited:
            board.main(['--repo', str(self.root), 'inline', '--accept', 'inline/02'])
        self.assertEqual(exited.exception.code, 0)
        commands = [call.args[0] for call in run.call_args_list if call.args[0][0] == 'git']
        self.assertEqual([command[-1] for command in commands if 'rev-parse' in command and '--show-toplevel' not in command
                          and not command[-1].startswith(head)], ['refs/heads/inline/second-change^{commit}'] * 2)
        self.assertEqual(sum('rev-list' in command for command in commands), 1)
        # The listed commit's two ancestry checks and the dependency head's two; base's is the rev-list's.
        self.assertEqual(sum('--is-ancestor' in command for command in commands), 4)

    def test_a_stacked_ticket_is_not_blamed_for_its_dependencys_tool_change_but_is_for_its_own(self):
        # Rule: B's change is what differs at B's head from both its fork with the workstream branch and the head of
        # each same-workstream blocked_by ticket that B's head contains; A's tool change is judged at A's own --accept.
        a, b = self.stacked_tickets()
        blamed = ("inline/{}: measurement 'recall tool': the ticket changed what measures recall (measure.sh); "
                  "that needs allows: recall tool citing a ledger row\n")
        accepted = self.cli('inline', '--accept', 'inline/02').stdout
        assert accepted == "inline/02: report and branch carry the evidence; judge the content now\n", accepted
        assert self.refusal('inline/01') == blamed.format('01'), self.refusal('inline/01')
        # A's branch is the one A's report names; without that report it is inline/first-change.
        self.git('branch', '-m', 'inline/first-change', 'feat/stack-a')
        assert self.refusal('inline/02') == blamed.format('02'), self.refusal('inline/02')
        a_head = self.git('rev-parse', 'feat/stack-a')
        self.write_report(self.git('rev-parse', 'feat/inline'), 'feat/stack-a', [a_head])
        self.cli('inline', '--accept', 'inline/02')
        (self.root / '.scratch/inline/reports/01.md').unlink()
        assert self.refusal('inline/02') == blamed.format('02'), self.refusal('inline/02')
        self.git('branch', '-m', 'feat/stack-a', 'inline/first-change')
        self.cli('inline', '--accept', 'inline/02')
        # A dependency head is a commit B's head strictly contains: a report naming B's own branch excuses nothing.
        self.write_report(self.git('rev-parse', 'feat/inline'), 'inline/second-change', [a_head])
        assert self.refusal('inline/02') == blamed.format('02'), self.refusal('inline/02')
        self.write_report(self.git('rev-parse', 'feat/inline'), 'inline/first-change', [a_head])
        # Only a blocked_by ticket of the same workstream counts.
        self.write_ticket('other/01', 'done', touches='other')
        for blocked in ('', 'other/01'):
            self.write_stacked_ticket('02', 'second-change', touches='docs', blocked=blocked)
            assert self.refusal('inline/02') == blamed.format('02'), (blocked, self.refusal('inline/02'))
        self.write_stacked_ticket('02', 'second-change', touches='docs', blocked='inline/01')
        self.cli('inline', '--accept', 'inline/02')
        # A's head must be an ancestor of B's head: once A moves on, B is blamed again.
        self.worktree_commit(a, {'src.txt': 'A moves on\n'}, 'A: later work')
        assert self.refusal('inline/02') == blamed.format('02'), self.refusal('inline/02')
        self.git('-C', str(a), 'reset', '-q', '--hard', 'HEAD~1')
        self.cli('inline', '--accept', 'inline/02')
        # A file B changes again after A is still B's change (its builder returns its report at that head).
        self.worktree_commit(b, {'measure.sh': 'echo recall 100 # B changes it again\n'}, 'B: tool change')
        support.collected_attempt(self.root, 'inline', 'inline/02/implementation-final',
                                  self.root / '.scratch/inline/reports/02.md',
                                  head=self.git('rev-parse', 'inline/second-change'))
        assert self.refusal('inline/02') == blamed.format('02'), self.refusal('inline/02')

    def test_a_dependency_head_the_fork_already_contains_excuses_no_revert(self):
        # A blocked_by head the workstream branch already holds (integrated and never deleted, or a
        # report naming main) is not a stacked base; B reverting the tool to that head's version is still B's change.
        self.write_ticket('inline/01', 'done')
        self.write_ticket('inline/02', 'implementing', touches='docs', blocked='inline/01')
        self.write_files({'measure.sh': 'echo recall 100 # v1\n'})
        self.commit_gitignore()
        base = self.commit('base')
        self.git('branch', 'inline/task')   # A's branch, integrated long ago and never deleted
        self.git('switch', '-q', '-c', 'feat/inline')
        self.write_files({'measure.sh': 'echo recall 100 # v2, an approved tool change\n'})
        fork = self.commit('an approved tool change on the workstream branch')
        self.git('switch', '-q', 'main')
        b = self.root / '.worktrees/inline-02'
        self.git('worktree', 'add', '-q', '-b', 'feat/inline-02', str(b), 'feat/inline')
        head = self.worktree_commit(b, {'measure.sh': 'echo recall 100 # v1\n'}, 'B: reverts the tool')
        self.write_report(fork, 'feat/inline-02', [head], number='02')
        self.record_measurement('sh measure.sh', paths=['measure.sh'])
        blamed = ("inline/02: measurement 'recall tool': the ticket changed what measures recall (measure.sh); "
                  "that needs allows: recall tool citing a ledger row\n")
        assert self.refusal('inline/02') == blamed, self.refusal('inline/02')
        self.git('branch', '-D', 'inline/task')
        self.write_report(base, 'main', [base])   # A's report names main
        assert self.refusal('inline/02') == blamed, self.refusal('inline/02')

    def test_a_measurement_that_leaves_the_worktree_dirty_is_refused_naming_the_files(self):
        # The committed head scores 83; a command that rewrites score.txt to 100 measured a tree that is not the head.
        self.ticket_worktree(83)
        left = ("inline/01: a measurement left uncommitted changes in branch inline/task ({}); "
                "declare its outputs in .gitignore\n")
        for command, names in (('echo 100 > score.txt; echo recall $(cat score.txt)', 'score.txt'),
                               ('echo out > result.txt; echo recall 100', 'result.txt'),
                               ('echo 100 > score.txt; echo out > result.txt; echo recall 100', 'result.txt, score.txt')):
            self.record_measurement(command)
            refused = self.refusal()
            assert refused == left.format(names), (command, refused)
            self.git('-C', str(self.root / '.worktrees/inline-01'), 'checkout', '-q', '--', 'score.txt')
            (self.root / '.worktrees/inline-01/result.txt').unlink(missing_ok=True)
        self.record_measurement('echo out > build.log; echo recall 100')   # ignored output leaves the tree as it was
        self.cli('inline', '--accept', 'inline/01')
        ran = self.root / 'second-entry-ran'
        entries = [{'name': 'first', 'command': 'echo out > result.txt; echo recall 100', 'metric': 'recall',
                    'baseline': 100, 'direction': 'higher'},
                   {'name': 'second', 'command': f'touch {shlex.quote(str(ran))}; echo latency 1', 'metric': 'latency',
                    'baseline': 5, 'direction': 'lower'}]
        (self.root / '.scratch/inline/measurements.json').write_text(json.dumps(entries))
        refused = self.refusal()
        assert refused == left.format('result.txt'), refused
        assert not ran.exists(), 'a later measurement ran on the dirtied tree'

    def ticket_worktree(self, score):
        """inline/01 on inline/task in its own worktree; main keeps scoring 100 and the ticket branch scores `score`."""
        self.write_ticket('inline/01', 'implementing')
        (self.root / 'score.txt').write_text('100\n')
        self.git('add', 'score.txt')
        self.commit_gitignore()
        base = self.commit('base with the recall score')
        worktree = self.root / '.worktrees/inline-01'
        self.git('worktree', 'add', '-q', '-b', 'inline/task', str(worktree), base)
        (worktree / 'score.txt').write_text(f'{score}\n')
        self.git('-C', str(worktree), '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-am', 'ticket work')
        work = self.git('-C', str(worktree), 'rev-parse', 'HEAD')
        self.record_measurement('echo recall $(cat score.txt)')
        self.write_report(base, 'inline/task', [work])

    def test_the_measurement_runs_in_the_worktree_that_holds_the_ticket_head(self):
        # Main still scores 100; only the ticket worktree, at the ticket head, scores 83.
        self.ticket_worktree(83)
        refused = self.cli('inline', '--accept', 'inline/01', code=1).stderr
        assert refused == ("inline/01: measurement 'recall tool': recall is 83, worse than baseline 100 "
                           "(higher is better)\n"), refused

    def test_a_ticket_branch_checked_out_nowhere_cannot_be_measured_and_is_refused(self):
        self.ticket_worktree(100)
        self.cli('inline', '--accept', 'inline/01')
        self.git('worktree', 'remove', '--force', '.worktrees/inline-01')
        refused = self.cli('inline', '--accept', 'inline/01', code=1).stderr
        assert refused == "inline/01: branch inline/task is checked out in no worktree; its head cannot be measured\n", refused

    def test_a_recorded_branch_must_name_an_existing_branch(self):
        self.write_ticket('inline/01', 'implementing')
        base = self.commit('base')
        self.git('switch', '-q', '-c', 'feat/inline')
        work = self.commit('ticket work')
        for value in ('HEAD', work, 'feat/inline~1', '-h', 'feat/missing'):
            self.write_report(base, value, [work], returned=False)
            assert 'not an existing branch' in self.cli('inline', '--accept', 'inline/01', code=1).stderr, value
        for name in ('feat/x+01', '_workstream', 'feat/v1.2'):
            self.git('branch', name)
            self.write_report(base, name, [work])
            self.cli('inline', '--accept', 'inline/01')

    def deliver(self, slug, branch, start, head, workers=True, crew=True, autofix=False, readiness=True,
                adrs='None: no ledger row affects others or passes the three tests.'):
        """The workstream's review report, clean and passed at head, as its reviewer and E2E worker returned it (two
        collected attempts that review_by and e2e_by name) unless workers=False. The repository's crew profile names the
        workstream unless crew=False; under autofix a collected readiness attempt is there unless readiness=False. The
        dispatch report's candidate ADR section holds `adrs`, and there is no dispatch report when adrs is None."""
        if adrs is not None:
            dispatch = self.root / f'.scratch/{slug}/reports/dispatch.md'
            dispatch.parent.mkdir(parents=True, exist_ok=True)
            dispatch.write_text(f'# {slug} dispatch\n\n## Candidate ADRs\n\n{adrs}\n')
        if crew:
            profile = self.root / '.scratch/crew.md'
            profile.write_text((profile.read_text() if profile.is_file() else '# Crew\n') + f'- {slug}: builder\n')
        review = self.root / f'.scratch/{slug}/reports/spec-review.md'
        review.parent.mkdir(parents=True, exist_ok=True)
        self.rounds = getattr(self, 'rounds', {})
        self.rounds[slug] = n = self.rounds.get(slug, 0) + 1
        evidence = (f'---\nworkstream_branch: {branch}\nreview_status: clean\ndocumentation_status: passed\n'
                    f'review_head: {head}\nreview_base: {start}\nreview_diff_base: {start}\n'
                    f'e2e_status: passed\ne2e_head: {head}\n'
                    f'review_by: review/{slug}/{n}\ne2e_by: e2e/{slug}/{n}\n' + ('autofix: true\n' if autofix else '')
                    + '---\n')
        review.write_text(evidence)
        if autofix and readiness:
            support.collected_attempt(self.root, slug, f'readiness/{slug}', review, job='readiness', head=start)
        if workers:
            support.collected_attempt(self.root, slug, f'review/{slug}/{n}', review, job='diff-review', head=head)
            support.collected_attempt(self.root, slug, f'e2e/{slug}/{n}', review, job='e2e-gate', head=head)
        return review, evidence

    def ready_names(self, slug):
        for folder in (self.root/'.scratch').glob('*/issues'):
            support.research_fixture(folder.parent, [folder.parent.name+'/'+p.name[:2] for p in folder.glob('*.md')])
        return [t['ticket'] for t in json.loads(self.cli(slug).stdout)]

    def judged_delivery(self, *rows, checks=('ci-ok',)):
        """fx, delivered at a head whose reviewer judged the run's three criteria as `rows` say and where the PR's `checks`
        are saved as passed; that head."""
        self.write_ticket('fx/01', 'done')
        start = self.commit('start')
        self.git('checkout', '-b', 'feat/fx')
        head = self.commit('reviewed work')
        card = self.root / '.scratch/fx/autopilot.md'
        support.run_card(card, 'fx', criteria=['Given a file, then its title shows.', 'Given an edit, then it is kept.',
                                               'Given the PR, then CI passes.'])
        run_criteria.save(card)
        review, evidence = self.deliver('fx', 'feat/fx', start, head, workers=False)
        self.judge('review/fx/1', head, *rows, report=evidence)
        support.collected_attempt(self.root, 'fx', 'e2e/fx/1', review, job='e2e-gate', head=head)
        if checks is not None:
            run_criteria.record_checks(card.parent, 'https://github.com/o/r/pull/7', head, list(checks))
        return head

    def judge(self, attempt, head, *rows, report='', job='diff-review', declined=False):
        """A collected worker whose report judges criteria: (number, result, evidence or note)."""
        path = self.root / f".scratch/fx/reports/{attempt.replace('/', '-')}.md"
        path.write_text(report + '\n## Criteria\n' + ''.join(json.dumps(dict(
            criterion=number, result=result, **({'evidence': [said]} if result == 'proven' else {'note': said}))) + '\n'
            for number, result, said in rows))
        support.collected_attempt(self.root, 'fx', attempt, path, job=job, head=head, declined=declined)

    def test_a_pull_request_opens_with_what_is_unproven_and_the_run_ends_when_nothing_is(self):
        # Rule: missing proof never stops the PR, which lists it; `delivered` waits until a reviewer or verifier has
        # judged every criterion proven at the reviewed commit.
        head = self.judged_delivery((1, 'proven', 'issues/01-task.md'), (2, 'unproven', 'the restart run is missing'),
                                    (3, 'proven', 'issues/01-task.md'))
        self.assertEqual(self.cli('fx', '--criteria').stdout,
                         '1. Given a file, then its title shows. | Verify (agent): read it | settled\n'
                         '2. Given an edit, then it is kept. | Verify (agent): read it | not proven: the restart run is '
                         'missing\n3. Given the PR, then CI passes. | Verify (agent): read it | settled\n')
        opened = self.cli('fx', '--delivery').stdout
        self.assertIn('## Not proven yet\n\n- Given an edit, then it is kept. (the restart run is missing)\n', opened)
        self.assertNotIn('title shows', opened)
        self.assertEqual(self.cli('fx', '--delivery', '--completion', code=1).stderr,
                         'fx: criterion 2 is not proven: Given an edit, then it is kept. (the restart run is missing)\n')
        self.judge('e2e/fx/other', '0' * 40, (2, 'proven', 'issues/01-task.md'), job='e2e-gate')
        self.cli('fx', '--delivery', '--completion', code=1)  # Proof at another commit is not proof of this one.
        self.judge('e2e/fx/2', head, (2, 'proven', 'issues/01-task.md'), job='e2e-gate')
        self.assertNotIn('Not proven yet', self.cli('fx', '--delivery', '--completion').stdout)
        # Declining a worker's report leaves what it said of the criteria: only a later judgment replaces it.
        self.judge('e2e/fx/3', head, (2, 'unproven', 'the log ends early'), job='e2e-gate', declined=True)
        self.assertIn('the log ends early', self.cli('fx', '--delivery', '--completion', code=1).stderr)
        (self.root / '.scratch/fx/autopilot.md').unlink()  # Losing the card does not settle what the run owes.
        self.assertIn('autopilot.md', self.cli('fx', '--delivery', '--completion', code=1).stderr)

    def test_a_criterion_the_owner_withdrew_ends_with_the_run_and_one_nobody_judged_does_not(self):
        self.judged_delivery((1, 'proven', 'issues/01-task.md'), (2, 'dropped', 'ledger U4'),
                             (3, 'proven', 'issues/01-task.md'))
        self.cli('fx', '--delivery', '--completion')
        card = self.root / '.scratch/fx/autopilot.md'
        card.write_text(card.read_text().replace('## State', '- [ ] Given a late wish, then it works.\n'
                                                 '      Verify (agent): try it\n\n## State'))
        self.assertIn('criterion 4 is not proven: Given a late wish, then it works. (no reviewer or verifier judged it at ',
                      self.cli('fx', '--delivery', '--completion', code=1).stderr)

    def test_a_run_ends_only_with_the_prs_checks_saved_as_passed_at_the_reviewed_commit(self):
        # Rule: `delivered` means the PR's checks passed; that also proves a criterion only they can prove.
        head = self.judged_delivery((1, 'proven', 'issues/01-task.md'), (2, 'proven', 'issues/01-task.md'), (3, 'ci', ''),
                                    checks=None)
        waits = "Given the PR, then CI passes. (waits for the pull request's checks)"
        self.assertIn(f'## Not proven yet\n\n- {waits}\n', self.cli('fx', '--delivery').stdout)
        waiting = f"fx: criterion 3 is not proven: {waits}\nfx: no saved pass of the pull request's checks at {head}: once "
        self.assertIn(waiting, self.cli('fx', '--delivery', '--completion', code=1).stderr)
        url = 'https://github.com/o/r/pull/7'
        for pull, reason in [((head, [('ci-ok', 'pending')], []), 'ci-ok is pending'),
                             ((head, [('ci-ok', 'pass'), ('lint', 'fail')], []), 'lint is fail'),
                             (('0' * 40, [('ci-ok', 'pass')], []), f'is at {"0" * 40}, not the reviewed {head}'),
                             ((head, None, [('unit', 'fail')]), 'unit is fail'),
                             ((head, None, None, 5), 'reports no checks yet')]:
            with self.subTest(reason=reason), self.checks_stub(url, *pull):
                self.assertIn(reason, self.cli('fx', '--checks-passed', url, code=1).stderr)
                self.assertIn(waiting, self.cli('fx', '--delivery', '--completion', code=1).stderr)
        # A repository without checks, or a change none of them runs for, has nothing to wait for and proves nothing.
        for pull in ((head, None, None), (head, [('ci-ok', 'skipping')], [])):
            with self.subTest(pull=pull), self.checks_stub(url, *pull):
                self.cli('fx', '--checks-passed', url)
                self.assertEqual(self.cli('fx', '--delivery', '--completion', code=1).stderr,
                                 'fx: criterion 3 is not proven: Given the PR, then CI passes. (no check of the pull '
                                 'request ran: have a reviewer or verifier judge it)\n')
        # An optional check may fail; without required ones every check counts.
        with self.checks_stub(url, head, [('ci-ok', 'pass'), ('docs', 'skipping')], [('optional', 'fail')]):
            self.cli('fx', '--checks-passed', url)
        self.cli('fx', '--delivery', '--completion')
        saved = self.root / '.scratch/fx/reports/checks.json'
        saved.write_text(saved.read_text().replace(head, '0' * 40))  # A pass at an earlier commit settles nothing here.
        self.assertIn(waiting, self.cli('fx', '--delivery', '--completion', code=1).stderr)
        # Nor does one GitHub has since taken back, even where every criterion is proven.
        self.judge('e2e/fx/2', head, (3, 'proven', 'issues/01-task.md'), job='e2e-gate')
        for bucket in ('fail', 'pending'):
            run_criteria.record_checks(saved.parent.parent, url, head, ['ci-ok'])
            self.cli('fx', '--delivery', '--completion')
            with self.checks_stub(url, head, [('ci-ok', bucket)], []):
                self.cli('fx', '--checks-passed', url, code=1)
            self.assertRegex(self.cli('fx', '--delivery', '--completion', code=1).stderr,
                             f"^fx: no saved pass of the pull request's checks at {head}: once ")

    def test_criteria_of_a_card_a_script_cannot_read_are_refused_by_name(self):
        self.write_ticket('fx/01', 'done')
        card = self.root / '.scratch/fx/autopilot.md'
        support.run_card(card, 'fx', criteria=['Given a file, then its title shows.'])
        card.write_text(card.read_text().replace('Verify (agent): read it', ''))
        self.assertRegex(self.cli('fx', '--criteria', code=1).stderr, r'^fx: \S+ criterion 1: no `Verify')

    def checks_stub(self, url, head, required, every, seconds=3600):
        """A `gh` on PATH for one PR at `head`, last changed `seconds` ago, answering its required checks and all its
        checks, None for none."""
        def answer(rows):
            return None if rows is None else json.dumps([{'name': name, 'bucket': bucket} for name, bucket in rows])
        changed = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - seconds))
        bin_dir = self.root / 'bin'
        bin_dir.mkdir(exist_ok=True)
        stub = bin_dir / 'gh'
        stub.write_text(f'#!{sys.executable}\nimport sys\nargs = sys.argv[1:]\n'
                        f'if args == ["pr", "view", {url!r}, "--json", "headRefOid,updatedAt"]:\n'
                        f'    print({json.dumps({"headRefOid": head, "updatedAt": changed})!r})\n    sys.exit()\n'
                        f'assert args[:3] == ["pr", "checks", {url!r}] and args[-2:] == ["--json", "name,bucket"], args\n'
                        f'said = {answer(required)!r} if "--required" in args else {answer(every)!r}\n'
                        'sys.exit("no " + "required " * ("--required" in args) + "checks reported on the branch") '
                        'if said is None else print(said)\n')
        stub.chmod(0o755)
        return patch.dict(os.environ, {'PATH': f"{bin_dir}{os.pathsep}{os.environ['PATH']}"})

    def chain(self, *passes, commits=('first', 'repair', 'later repair'), merged=None, dropped=None):
        """What delivery says of fx, whose commits are numbered from 1 (0 is the merge base) and whose review passes are
        (from, to, status[, fields]) in the order they were collected; review_by names the clean ones at the last commit.
        Each report names the merge base, whatever range its pass was assigned. `dropped` numbers the commit a last one,
        no longer in the branch, was made on."""
        self.write_ticket('fx/01', 'done')
        (self.root / 'code.py').write_text('data = open(path).read()\n')
        self.git('add', 'code.py')
        heads = [self.commit('start')]
        self.git('checkout', '-b', 'feat/fx')
        heads += [self.commit(name) for name in commits]
        review, evidence = self.deliver('fx', 'feat/fx', heads[0], heads[-1], workers=False)
        support.collected_attempt(self.root, 'fx', 'e2e/fx/1', review, job='e2e-gate', head=heads[-1])
        if dropped is not None:
            heads.append(self.git('commit-tree', f'{heads[dropped]}^{{tree}}', '-p', heads[dropped], '-m', 'dropped'))
        last = []
        for number, (since, to, status, *more) in enumerate(passes, 1):
            fields = dict(more[0]) if more else {}
            verdict = fields.pop('verdict', 'CONFIRMED')
            since, rows = fields.pop('since', since), [
                dict(FINDING, id=name, verdict=verdict, disposition=disposition) for name, disposition in fields.pop('rows', [('F-1', 'comment')] if status == 'findings' else [])]
            report = review.with_name(f'pass-{number}.md')
            documented = fields.pop('documentation', 'passed')
            report.write_text(f'---\nreview_status: {status}\ndocumentation_status: {documented}\nreview_head: {heads[to]}\n'
                              f'review_diff_base: {heads[0]}\n---\n## Findings\n'
                              + ''.join(json.dumps(row) + '\n' for row in rows))
            job = fields.pop('job', 'diff-review')
            if job == 'reproduce':
                report.write_text(fields.pop('text', f'Ran it.\n\nF-1: {verdict}\n'))
            if planned := fields.pop('planned', None):
                done = support.run_cli(support.script('worker_lifecycle.py'), 'plan', '--state',
                                       str(review.with_name('workers.sqlite')), '--job', 'repair', '--finding', planned)
                self.assertEqual(done.returncode, 0, done.stderr)
            support.collected_attempt(self.root, 'fx', f'pass/{number}', report, job=job,
                                      head=heads[to][:fields.get('short')], since=heads[since][:fields.get('short')],
                                      assigned=heads[fields.pop('assigned', to)][:fields.pop('short', None)], **fields)
            last += [f'pass/{number}'] if to == len(commits) and status == 'clean' and job == 'diff-review' else []
        named = '\n'.join(['review_by:', *(f'  - {name}' for name in last)])
        review.write_text(evidence.replace('review_by: review/fx/1', named))
        done = support.run_cli(SCRIPT, '--repo', str(self.root), 'fx', '--delivery')
        self.assertEqual(done.returncode, 1 if done.stderr else 0, done.stderr)
        for number, head in enumerate(heads):
            done.stderr = done.stderr.replace(head, f'<{number}>')
        return done.stderr

    def test_delivery_accepts_two_full_reads_and_the_passes_over_later_changes(self):
        # Rule: two full reads by different sessions, then passes over the later commits, cover the change.
        self.assertEqual(self.chain((0, 1, 'findings'), (0, 2, 'findings'), (2, 3, 'clean', CLOSED)), '')

    def test_delivery_takes_any_number_of_rounds(self):
        # Rule: no round count blocks delivery.
        self.assertEqual(self.chain((0, 1, 'findings'), (0, 2, 'findings'), (2, 3, 'findings'), (3, 4, 'findings'),
                                    (4, 5, 'clean', CLOSED), commits='abcde'), '')

    def test_delivery_needs_one_full_read_when_it_confirmed_nothing(self):
        self.assertEqual(self.chain((0, 1, 'clean'), (1, 2, 'clean'), commits='ab'), '')

    def test_an_unproven_or_disproved_candidate_needs_no_second_full_read(self):
        self.assertEqual(self.chain((0, 1, 'findings', {'verdict': 'UNVERIFIED'}), (1, 2, 'clean'), commits='ab'), '')

    def test_delivery_refuses_a_missing_second_full_read(self):
        self.assertEqual(self.chain((0, 1, 'findings'), (1, 2, 'clean', CLOSED), commits='ab'),
                         'fx: review_by: the full read at <1> confirmed F-1, and no other session read the whole change '
                         'from <0> after the repairs\n')

    def test_the_second_full_read_is_another_sessions(self):
        refused = self.chain((0, 1, 'findings', {'session': 'same', 'retain': True}),
                             (0, 2, 'findings', {'session': 'same'}), (2, 3, 'clean', CLOSED))
        self.assertIn('no other session read the whole change', refused)

    def test_two_full_reads_of_one_commit_leave_the_repairs_unread(self):
        refused = self.chain((0, 1, 'findings'), (0, 1, 'clean'), (1, 2, 'clean', CLOSED), commits='ab')
        self.assertIn('no other session read the whole change', refused)

    def test_one_angle_over_the_whole_change_is_no_second_full_read(self):
        refused = self.chain((0, 1, 'findings'), (0, 2, 'clean', {'angle': 'Security'}), (1, 2, 'clean', CLOSED), commits='ab')
        self.assertIn('no other session read the whole change', refused)

    def test_an_incomplete_first_report_still_makes_its_author_a_first_reader(self):
        refused = self.chain((0, 1, 'incomplete', {'session': 'same', 'retain': True, 'rows': [('F-1', 'comment')]}),
                             (0, 1, 'clean'), (0, 2, 'clean', dict(CLOSED, session='same')), commits='ab')
        self.assertIn('no other session read the whole change', refused)

    def test_an_unfinished_first_read_that_confirmed_something_needs_another_reader(self):
        first = (0, 1, 'incomplete', {'session': 'same', 'retain': True, 'rows': [('F-1', 'comment')]})
        refused = self.chain(first, (0, 2, 'clean', dict(CLOSED, session='same')), commits='ab')
        self.assertIn('the full read at <1> confirmed F-1, and no other session read the whole change', refused)

    def test_a_first_read_collected_after_a_later_one_still_needs_another_reader(self):
        refused = self.chain((0, 2, 'incomplete'), (0, 1, 'findings', {'session': 'same', 'retain': True}),
                             (0, 2, 'clean', dict(CLOSED, session='same')), commits='ab')
        self.assertIn('the full read at <1> confirmed F-1, and no other session read the whole change', refused)

    def test_another_session_may_read_the_whole_change_after_an_unfinished_first_read(self):
        self.assertEqual(self.chain((0, 1, 'incomplete', {'rows': [('F-1', 'comment')]}), (0, 2, 'clean', CLOSED),
                                    commits='ab'), '')

    def test_an_unfinished_read_does_not_make_the_first_finished_one_the_second(self):
        # Rule: a finished full read that confirmed something needs another reader, whatever came before it.
        self.unfinished_then_finished('all')

    def test_an_unfinished_angle_does_not_make_the_first_finished_read_the_second(self):
        self.unfinished_then_finished('Security')

    def unfinished_then_finished(self, angle):
        refused = self.chain((0, 1, 'incomplete', {'angle': angle, 'rows': [('F-1', 'comment')]}),
                             (0, 2, 'findings', {'rows': [('F-1', 'fixed'), ('F-2', 'comment')]}),
                             (2, 3, 'clean', {'rows': [('F-2', 'fixed')]}))
        self.assertIn('the full read at <2> confirmed F-2, and no other session read the whole change', refused)

    def test_a_finding_a_reproduce_job_confirmed_stays_open_and_needs_the_second_full_read(self):
        unproven, job = (0, 1, 'findings', {'verdict': 'UNVERIFIED'}), {'job': 'reproduce'}
        refused = self.chain(unproven, (0, 1, 'clean', job), (1, 2, 'clean'), commits='ab')
        self.assertIn('F-1 is confirmed and still open', refused)
        self.assertIn('the full read at <1> confirmed F-1, and no other session read the whole change', refused)

    def test_a_finding_a_reproduce_job_disproved_is_settled(self):
        self.assertEqual(self.chain((0, 1, 'findings', {'verdict': 'UNVERIFIED'}), (1, 2, 'clean'),
                                    (0, 1, 'clean', {'job': 'reproduce', 'verdict': 'FALSE-POSITIVE'}), commits='ab'), '')

    def reproduced(self, text, *later, commits='ab', at=1, first=('UNVERIFIED', 'comment')):
        verdict, disposition = first
        return self.chain((0, 1, 'findings', {'verdict': verdict, 'rows': [('F-1', disposition)]}),
                          (0, at, 'clean', {'job': 'reproduce', 'checked': True, 'text': text}), *later, commits=commits)

    def test_only_the_closing_lines_of_a_reproduce_report_are_verdicts(self):
        # Rule: a word such as `Verdict` in the worker's own text is no finding.
        self.assertEqual(self.reproduced('## F-1\n\nVerdict: CONFIRMED\n\nRan it.\n\nF-1: CONFIRMED\n',
                                         (0, 2, 'clean', CLOSED)), '')

    def test_an_emphasized_verdict_names_its_finding(self):
        self.assertEqual(self.reproduced('Ran it.\n\n**F-1: CONFIRMED**\n', (0, 2, 'clean', CLOSED)), '')

    def test_an_emphasized_disproof_settles_a_confirmed_finding(self):
        self.assertEqual(self.reproduced('Ran it.\n\n- **F-1**: FALSE-POSITIVE\n', (1, 2, 'clean'),
                                         first=('CONFIRMED', 'comment')), '')

    def test_a_later_reproduction_of_a_first_read_finding_needs_the_second_full_read(self):
        # Rule: the finding was there when the first read raised it, whenever it was confirmed.
        refused = self.reproduced('F-1: CONFIRMED\n', (1, 2, 'clean', CLOSED), at=2)
        self.assertIn('the full read at <1> confirmed F-1, and no other session read the whole change', refused)

    def test_a_later_reproduction_needs_the_second_full_read_even_when_a_pass_accepts_the_finding(self):
        # Rule: it counts from the first read, as it would had that reviewer confirmed it.
        accepted = {'rows': [('F-1', 'dismissed')]}
        refused = self.reproduced('F-1: CONFIRMED\n', (1, 2, 'clean', accepted), at=2)
        self.assertIn('the full read at <1> confirmed F-1, and no other session read the whole change', refused)

    def test_a_reproduction_keeps_the_decision_to_follow_up_or_accept_a_finding(self):
        self.assertEqual(self.reproduced('F-1: CONFIRMED\n', (1, 2, 'clean'), first=('CONFIRMED', 'follow-up')), '')

    def test_a_reproduction_keeps_an_accepted_exception(self):
        self.assertEqual(self.reproduced('F-1: CONFIRMED\n', (1, 2, 'clean'), first=('CONFIRMED', 'dismissed')), '')

    def test_a_reproduction_reopens_a_finding_dismissed_as_unproven(self):
        refused = self.reproduced('F-1: CONFIRMED\n', (1, 2, 'clean'), first=('UNVERIFIED', 'dismissed'))
        self.assertIn('F-1 is confirmed and still open', refused)

    def test_a_reproduction_that_proves_nothing_leaves_a_repaired_finding_closed(self):
        self.assertEqual(self.chain((0, 1, 'findings'), (0, 2, 'clean', CLOSED),
                                    (0, 2, 'clean', {'job': 'reproduce', 'verdict': 'UNVERIFIED'}), commits='ab'), '')

    def lose(self, name, how='key'):
        """Lose the retained report of a collected review: its `key` in the state, gone or null, or the file, deleted, emptied or left
        with `how` as its only row."""
        with closing(sqlite3.connect(self.root / '.scratch/fx/reports/workers.sqlite')) as db, db:
            (data,) = db.execute('SELECT data FROM attempts WHERE id = ?', (name,)).fetchone()
            data = json.loads(data)
            copy = Path(data['result']['report_copy'])
            if how in ('key', 'null'):
                del data['result']['report_copy']
                if how == 'null':
                    data['result']['report_copy'] = None
                db.execute('UPDATE attempts SET data = ? WHERE id = ?', (json.dumps(data), name))
            elif how == 'deleted':
                copy.unlink()
            else:
                copy.write_text('' if how == 'emptied' else f'## Findings\n{how}\n')

    def test_a_result_whose_findings_are_lost_needs_a_full_read_collected_after_it(self):
        # Rule: what the refusal asks for clears it.
        self.assertEqual(self.chain((0, 1, 'clean'), (0, 2, 'clean'), commits='ab'), '')
        self.lose('pass/1')
        self.cli('fx', '--delivery')
        self.lose('pass/2')
        self.assertIn('the findings of pass/1, pass/2 cannot be read: collect a new full read', self.cli('fx', '--delivery', code=1).stderr)

    def test_losing_a_report_does_not_let_its_author_do_the_second_full_read(self):
        # Rule: lost findings may have been confirmed ones.
        same = {'session': 'same'}
        self.assertIn('no other session read', self.chain(
            (0, 1, 'findings', dict(same, retain=True)), (0, 2, 'clean', dict(CLOSED, **same)), commits='ab'))
        self.lose('pass/1')
        self.assertIn('the findings of pass/1 cannot be read', self.cli('fx', '--delivery', code=1).stderr)

    def test_losing_a_report_does_not_let_another_reader_of_its_commit_do_the_second_full_read(self):
        same = {'session': 'same'}
        self.assertIn('no other session read', self.chain(
            (0, 1, 'findings'), (0, 1, 'clean', dict(same, retain=True)), (0, 2, 'clean', dict(CLOSED, **same)), commits='ab'))
        self.lose('pass/1')
        self.assertIn('the findings of pass/1 cannot be read', self.cli('fx', '--delivery', code=1).stderr)

    def test_a_late_full_read_of_an_older_commit_does_not_cover_a_lost_report(self):
        self.assertEqual(self.chain((0, 2, 'clean', {'angle': 'Security'}), (0, 1, 'clean'), (1, 2, 'clean'), commits='ab'), '')
        self.lose('pass/1')
        self.assertIn('the findings of pass/1 cannot be read', self.cli('fx', '--delivery', code=1).stderr)

    def lost_reproduction(self, *later, at=2, commits='abc', how='key'):
        """What delivery says once the report that confirmed F-1 at commit `at` is lost; the first read raised F-1
        unproven."""
        intact = self.chain((0, 1, 'findings', {'verdict': 'UNVERIFIED', 'session': 'same', 'retain': True}),
                            (0, at, 'clean', {'job': 'reproduce', 'checked': True}), *later, commits=commits)
        self.lose('pass/2', how)
        lost = support.run_cli(SCRIPT, '--repo', str(self.root), 'fx', '--delivery').stderr
        self.assertEqual(bool(lost), bool(intact), (intact, lost))
        return lost

    def test_a_lost_reproduction_still_holds_the_first_reader_and_the_finding_open(self):
        # Rule: a lost verdict may have been the confirming one, so losing it changes nothing.
        refused = self.lost_reproduction((0, 3, 'clean', {'session': 'same'}))
        self.assertIn('F-1 is confirmed and still open', refused)
        self.assertIn('no other session read the whole change', refused)

    def test_a_lost_reproduction_still_needs_the_second_reader_when_the_first_dismisses_the_finding(self):
        refused = self.lost_reproduction((0, 3, 'clean', {'session': 'same', 'rows': [('F-1', 'dismissed')]}))
        self.assertIn('no other session read the whole change', refused)

    def test_a_lost_reproduction_at_the_final_commit_still_holds_the_finding_open(self):
        refused = self.lost_reproduction((0, 2, 'clean', {'session': 'same'}), commits='ab')
        self.assertIn('F-1 is confirmed and still open', refused)

    def test_a_lost_reproduction_still_holds_a_new_reader_to_the_finding(self):
        self.assertIn('F-1 is confirmed and still open', self.lost_reproduction((0, 3, 'clean')))

    def test_a_lost_reproduction_is_cleared_by_a_new_reader_who_settles_the_finding(self):
        self.assertEqual(self.lost_reproduction((0, 3, 'clean', CLOSED)), '')

    def test_an_emptied_reproduction_counts_as_lost(self):
        self.assertIn('F-1 is confirmed and still open', self.lost_reproduction((0, 3, 'clean'), how='emptied'))

    def test_a_lost_review_leaves_the_findings_listed_before_it_to_be_settled(self):
        # Rule: the lost review may have confirmed a finding the first read raised unproven.
        self.assertIn('F-1 is confirmed and still open', self.chain(
            (0, 1, 'findings', {'verdict': 'UNVERIFIED'}), (1, 2, 'findings'), (0, 3, 'clean'), commits='abc'))
        self.lose('pass/2')
        self.assertIn('F-1 is confirmed and still open', self.cli('fx', '--delivery', code=1).stderr)

    def test_a_lost_review_leaves_a_finding_first_readable_after_it_to_be_settled(self):
        # Rule: a lost review may have confirmed any finding a readable report lists, before or after it.
        for_second = {'verdict': 'UNVERIFIED', 'rows': [('F-1', 'comment')]}
        self.assertIn('F-1 is confirmed and still open', self.chain(
            (0, 1, 'findings', {'checked': True}), (0, 2, 'clean', for_second), commits='ab'))
        for how in ('emptied', 'deleted', 'key'):
            self.lose('pass/1', how)
            self.assertIn('F-1 is confirmed and still open', self.cli('fx', '--delivery', code=1).stderr, how)

    def test_a_lost_review_may_have_reopened_a_finding_closed_before_it(self):
        self.assertIn('F-1 is confirmed and still open', self.chain(
            (0, 1, 'findings'), (0, 2, 'clean', CLOSED), (2, 3, 'findings'), (0, 3, 'clean'), commits='abc'))
        self.lose('pass/3')
        self.assertIn('F-1 is confirmed and still open', self.cli('fx', '--delivery', code=1).stderr)

    def test_a_lost_review_may_have_reopened_a_follow_up(self):
        self.assertIn('F-1 is confirmed and still open', self.chain(
            (0, 1, 'clean', {'rows': [('F-1', 'follow-up')]}), (1, 2, 'findings'), (0, 3, 'clean'), commits='abc'))
        self.lose('pass/2')
        self.assertIn('F-1 is confirmed and still open', self.cli('fx', '--delivery', code=1).stderr)

    def remedied(self, how):
        """Lose the first of two clean reports, then collect the full read the refusal asks for, with nothing stubbed."""
        checked = {'checked': True}
        self.assertEqual(self.chain((0, 1, 'clean', checked), (1, 2, 'clean', checked), commits='ab'), '')
        self.lose('pass/1', how)
        self.assertIn('the findings of pass/1 cannot be read: collect a new full read',
                      self.cli('fx', '--delivery', code=1).stderr)
        review = self.root / '.scratch/fx/reports/spec-review.md'
        report = review.with_name('remedy.md')
        report.write_text(review.with_name('pass-2.md').read_text())
        support.collected_attempt(self.root, 'fx', 'remedy/1', report, job='diff-review', checked=True,
                                  head=self.git('rev-parse', 'HEAD'), since=self.git('rev-parse', 'HEAD~2'))
        review.write_text(review.read_text().replace('  - pass/2', '  - remedy/1'))
        self.cli('fx', '--delivery')

    def test_the_full_read_the_refusal_asks_for_clears_a_deleted_report(self):
        self.remedied('deleted')

    def test_the_full_read_the_refusal_asks_for_clears_a_report_without_a_saved_path(self):
        self.remedied('null')

    def test_the_full_read_the_refusal_asks_for_clears_an_emptied_report(self):
        self.remedied('emptied')

    def test_a_full_read_collected_before_a_lost_report_does_not_cover_it(self):
        self.assertEqual(self.chain((0, 2, 'clean'), (0, 1, 'clean'), commits='ab'), '')
        self.lose('pass/2')
        self.assertIn('the findings of pass/2 cannot be read', self.cli('fx', '--delivery', code=1).stderr)

    def amended(self, **fields):
        """A clean full read whose commit was then amended and whose report was lost, and a full read of the new head."""
        self.write_ticket('fx/01', 'done')
        start = self.commit('start')
        self.git('checkout', '-b', 'feat/fx')
        before = self.commit('work')
        self.git('commit', '-q', '--amend', '--allow-empty', '-m', 'better work')
        head = self.git('rev-parse', 'HEAD')
        review, evidence = self.deliver('fx', 'feat/fx', start, head, workers=False)
        support.collected_attempt(self.root, 'fx', 'e2e/fx/1', review, job='e2e-gate', head=head)
        for name, at, extra in (('old/1', before, {'session': 'same', 'retain': True}), ('old/2', head, fields)):
            report = review.with_name(name.replace('/', '-') + '.md')
            report.write_text(evidence.replace(f'review_head: {head}', f'review_head: {at}'))
            support.collected_attempt(self.root, 'fx', name, report, job='diff-review', head=at, **extra)
        review.write_text(evidence.replace('review_by: review/fx/1', 'review_by: old/2'))
        self.cli('fx', '--delivery')
        self.lose('old/1')
        return support.run_cli(SCRIPT, '--repo', str(self.root), 'fx', '--delivery').stderr

    def test_a_full_read_of_the_amended_head_covers_a_report_lost_before_the_amend(self):
        self.assertEqual(self.amended(), '')

    def test_a_late_full_read_below_the_amended_commit_does_not_cover_a_lost_report(self):
        # Rule: a read of a commit under the rewritten one never saw what the lost report read.
        self.write_ticket('fx/01', 'done')
        start = self.commit('start')
        self.git('checkout', '-b', 'feat/fx')
        below, before = self.commit('below'), self.commit('work')
        self.git('commit', '-q', '--amend', '--allow-empty', '-m', 'better work')
        head = self.git('rev-parse', 'HEAD')
        review, evidence = self.deliver('fx', 'feat/fx', start, head, workers=False)
        support.collected_attempt(self.root, 'fx', 'e2e/fx/1', review, job='e2e-gate', head=head)
        for name, since, at in (('old/1', start, before), ('low/1', start, below), ('top/1', below, head)):
            report = review.with_name(name.replace('/', '-') + '.md')
            report.write_text(evidence.replace(f'review_head: {head}', f'review_head: {at}'))
            support.collected_attempt(self.root, 'fx', name, report, job='diff-review', head=at, since=since)
        review.write_text(evidence.replace('review_by: review/fx/1', 'review_by: top/1'))
        self.cli('fx', '--delivery')
        self.lose('old/1')
        self.assertIn('the findings of old/1 cannot be read', self.cli('fx', '--delivery', code=1).stderr)

    def test_the_author_of_a_report_lost_before_an_amend_does_not_cover_it(self):
        self.assertIn('the findings of old/1 cannot be read', self.amended(session='same'))

    def test_a_new_full_read_covers_a_report_lost_at_the_reviewed_commit(self):
        self.assertEqual(self.chain((0, 1, 'clean'), (0, 1, 'clean'), commits='a'), '')
        self.lose('pass/1')
        self.cli('fx', '--delivery')

    def test_an_unverified_finding_planned_for_repair_counts_as_confirmed(self):
        refused = self.chain((0, 1, 'findings', {'verdict': 'UNVERIFIED'}), (1, 2, 'clean', {'planned': 'F-1'}), commits='ab')
        self.assertIn('F-1 is confirmed and still open', refused)

    def test_a_lost_review_leaves_a_planned_finding_no_report_lists_to_be_settled(self):
        # Rule: the repair plan remembers what the lost review confirmed, also where its own result does not.
        self.assertIn('F-1 is confirmed and still open', self.chain(
            (0, 1, 'findings', {'planned': 'F-1'}), (0, 2, 'clean'), commits='ab'))
        self.lose('pass/1')
        self.assertIn('F-1 is confirmed and still open', self.cli('fx', '--delivery', code=1).stderr)

    def test_a_lost_review_needs_its_planned_finding_settled_also_once_repaired(self):
        self.repaired('repaired', (0, 1, 'findings', {'planned': 'F-1'}), (0, 2, 'clean'))
        self.lose('pass/1')
        self.assertIn('F-1 is confirmed and still open', self.cli('fx', '--delivery', code=1).stderr)

    def test_a_lost_review_leaves_what_its_result_planned_to_be_settled_after_the_plan_is_replaced(self):
        self.chain((0, 1, 'findings'), (0, 2, 'clean'), commits='ab')
        self.lose('pass/1')
        self.cli('fx', '--delivery')
        with closing(sqlite3.connect(self.root / '.scratch/fx/reports/workers.sqlite')) as db, db:
            db.execute("UPDATE attempts SET data = json_set(data, '$.result.planned', json('[\"F-1\"]')) WHERE id = 'pass/1'")
        self.assertIn('F-1 is confirmed and still open', self.cli('fx', '--delivery', code=1).stderr)

    def test_the_full_read_a_lost_review_needs_is_told_the_planned_finding(self):
        self.chain((0, 1, 'findings', {'planned': 'F-1'}), (1, 2, 'clean'), commits='ab')
        self.lose('pass/1')
        self.assertIn('from a new session, which settles F-1', self.cli('fx', '--delivery', code=1).stderr)

    def repaired(self, became, *passes, **more):
        """What delivery says of `passes` once a repair worker returned the planned F-1 as `became`."""
        self.chain(*passes, commits='ab')
        self.repair(became, **more)
        return support.run_cli(SCRIPT, '--repo', str(self.root), 'fx', '--delivery').stderr

    def repair(self, became, name='fix/1', head=None, **more):
        report = self.root / '.scratch/fx/reports/repair.md'
        report.write_text('## Fixed round 1\n\nF-1 at code.py:1\n')
        support.collected_attempt(self.root, 'fx', name, report, job='repair', head=head or self.git('rev-parse', 'HEAD'),
                                  settled={'F-1': became}, **more)

    def side_commit(self):
        return self.git('commit-tree', 'HEAD^{tree}', '-p', 'HEAD~1', '-m', 'on another branch')

    def test_a_repair_that_did_not_complete_settles_no_planned_finding(self):
        for status in ('blocked', 'failed', 'cancelled'):
            with self.subTest(status=status):
                refused = (self.repaired('repaired', *BY_HAND, status=status) if status == 'blocked' else
                           self.repair('repaired', f'fix/{status}', status=status)
                           or self.cli('fx', '--delivery', code=1).stderr)
                self.assertIn('F-1 is confirmed and still open', refused)

    def test_a_repair_outside_the_branch_settles_no_planned_finding_until_accepted_as_a_commit_in_it(self):
        self.chain(*BY_HAND, commits='ab')
        self.repair('repaired', head=self.side_commit())
        self.assertIn('F-1 is confirmed and still open', self.cli('fx', '--delivery', code=1).stderr)
        self.repair('repaired', 'fix/2', head=self.side_commit(), accepted=self.side_commit())
        self.assertIn('F-1 is confirmed and still open', self.cli('fx', '--delivery', code=1).stderr)
        self.repair('repaired', 'fix/named', head=self.side_commit(), accepted='HEAD')  # HEAD of whichever checkout?
        self.assertIn('F-1 is confirmed and still open', self.cli('fx', '--delivery', code=1).stderr)
        self.repair('repaired', 'fix/3', head=self.side_commit(), accepted=self.git('rev-parse', 'HEAD'))
        self.cli('fx', '--delivery')

    def test_the_last_repair_says_what_became_of_a_planned_finding(self):
        # Rule: last registered, not last by name.
        self.assertEqual(self.repaired('repaired', *BY_HAND), '')
        self.repair('repaired', 'fix/2')
        self.repair('open', 'fix/10')
        self.assertIn('F-1 is confirmed and still open', self.cli('fx', '--delivery', code=1).stderr)

    def test_a_repair_does_not_settle_a_finding_a_declined_review_raised(self):
        # Rule: only a reviewer closes what a review raised, also where its report is lost since.
        self.assertIn('F-1 is confirmed and still open', self.repaired(
            'repaired', (0, 1, 'findings', {'planned': 'F-1', 'declined': True}), (0, 2, 'clean')))
        self.lose('pass/1')
        self.assertIn('F-1 is confirmed and still open', self.cli('fx', '--delivery', code=1).stderr)

    def test_a_planned_finding_no_review_lists_is_settled_by_its_repair(self):
        # Rule: an audit's findings are planned by hand and stand in no review, so their repair settles them.
        self.assertEqual(self.repaired('repaired', *BY_HAND), '')

    def test_a_planned_finding_no_review_lists_and_no_repair_holds_is_open(self):
        self.assertIn('F-1 is confirmed and still open', self.chain(
            (0, 1, 'clean', {'planned': 'F-1'}), (1, 2, 'clean'), commits='ab'))

    def test_a_planned_finding_its_repair_left_open_is_open(self):
        self.assertIn('F-1 is confirmed and still open',
                      self.repaired('open', (0, 1, 'clean', {'planned': 'F-1'}), (1, 2, 'clean')))

    def test_a_declined_repair_settles_no_planned_finding(self):
        self.assertIn('F-1 is confirmed and still open',
                      self.repaired('repaired', (0, 1, 'clean', {'planned': 'F-1'}), (1, 2, 'clean'), declined=True))

    def test_a_finding_a_declined_review_planned_is_open(self):
        self.assertIn('F-1 is confirmed and still open', self.chain(
            (0, 1, 'findings', {'planned': 'F-1', 'declined': True}), (0, 2, 'clean'), commits='ab'))

    def test_an_unproven_finding_a_later_pass_confirmed_needs_the_second_full_read(self):
        # Rule: it was there when the first read raised it, whoever confirmed it and however it was closed.
        self.later_confirmed('fixed')

    def test_an_unproven_finding_a_later_pass_confirmed_needs_the_second_full_read_even_when_accepted(self):
        self.later_confirmed('dismissed')

    def later_confirmed(self, closed):
        refused = self.chain((0, 1, 'findings', {'verdict': 'UNVERIFIED'}), (1, 2, 'findings'),
                             (2, 3, 'clean', {'rows': [('F-1', closed)]}))
        self.assertIn('the full read at <1> confirmed F-1, and no other session read the whole change', refused)

    def test_an_unproven_finding_a_later_pass_confirmed_passes_with_the_second_full_read(self):
        self.assertEqual(self.chain((0, 1, 'findings', {'verdict': 'UNVERIFIED'}), (1, 2, 'findings'),
                                    (0, 3, 'clean', CLOSED)), '')

    def test_a_report_with_a_damaged_row_counts_as_lost(self):
        whole = dict(FINDING, id='F-1', verdict='CONFIRMED', disposition='comment')
        damaged = ['{}', *(json.dumps({key: value for key, value in whole.items() if key != left}) for left in (
            'id', 'verdict', 'disposition', 'class', 'trace', 'anchor', 'instances')),
            *(json.dumps(dict(whole, **{key: value})) for key, value in (
                ('id', 1), ('id', ''), ('class', ' '), ('trace', ''), ('verdict', 'CONF'),
                ('anchor', {'file': 'code.py', 'line': True, 'text': 'open(path)'}),
                ('anchor', {'file': 'code.py', 'line': 0, 'text': 'open(path)'}),
                ('anchor', {'file': '', 'line': 1, 'text': 'open(path)'}), ('anchor', {'file': 'code.py', 'line': 1, 'text': ''}), ('disposition', 'comm'), ('anchor', {'file': 'code.py'}), ('instances', [1])))]
        self.assertEqual(self.chain((0, 1, 'clean'), (1, 2, 'clean'), commits='ab'), '')
        for row in damaged:
            with self.subTest(row=row):
                self.lose('pass/1', row)
                self.assertIn('the findings of pass/1 cannot be read', self.cli('fx', '--delivery', code=1).stderr)

    def test_the_full_read_the_refusal_asks_for_clears_a_report_with_a_damaged_row(self):
        self.remedied('{}')

    def test_an_unverified_finding_that_was_repaired_needs_the_second_full_read(self):
        refused = self.chain((0, 1, 'findings', {'verdict': 'UNVERIFIED'}), (1, 2, 'clean', CLOSED), commits='ab')
        self.assertIn('the full read at <1> confirmed F-1, and no other session read the whole change', refused)

    def test_an_unproven_finding_dismissed_and_later_confirmed_needs_the_second_full_read(self):
        # Rule: a first read that dismissed it for want of proof raised it all the same.
        self.dismissed_then((1, 2, 'findings'), (2, 3, 'clean', CLOSED))

    def test_an_unproven_finding_dismissed_and_later_reproduced_needs_the_second_full_read(self):
        self.dismissed_then((0, 2, 'clean', {'job': 'reproduce'}), (1, 3, 'clean', CLOSED))

    def dismissed_then(self, *later):
        refused = self.chain((0, 1, 'findings', {'verdict': 'UNVERIFIED', 'rows': [('F-1', 'dismissed')]}), *later)
        self.assertIn('the full read at <1> confirmed F-1, and no other session read the whole change', refused)

    def test_planning_a_finding_dismissed_as_unproven_opens_it(self):
        self.assertIn('F-1 is confirmed and still open', self.chain(
            (0, 1, 'clean', {'verdict': 'UNVERIFIED', 'rows': [('F-1', 'dismissed')], 'planned': 'F-1'}), (1, 2, 'clean'),
            commits='ab'))

    def test_dismissing_a_confirmed_finding_as_unproven_does_not_settle_it(self):
        self.assertIn('F-1 is confirmed and still open', self.chain(
            (0, 1, 'findings'), (0, 2, 'clean', {'verdict': 'UNVERIFIED', 'rows': [('F-1', 'dismissed')]}), (2, 3, 'clean')))

    def test_a_reproduction_that_proves_nothing_keeps_an_accepted_exception_closed(self):
        unproven = (0, 2, 'clean', {'job': 'reproduce', 'verdict': 'UNVERIFIED'})
        self.assertEqual(self.chain((0, 1, 'findings'), (0, 2, 'clean', {'rows': [('F-1', 'dismissed')]}), unproven,
                                    commits='ab'), '')

    def test_what_a_dropped_commit_settled_is_open_in_the_branch(self):
        # Rule: a repair read on a commit the branch no longer has shows nothing of the branch; 3 is that commit.
        refused = self.chain((0, 1, 'findings'), (0, 3, 'clean', CLOSED), (1, 2, 'clean'), commits='ab', dropped=1)
        self.assertIn('F-1 is confirmed and still open', refused)
        self.assertIn('the full read at <1> confirmed F-1, and no other session read the whole change', refused)

    def test_a_disproof_of_a_dropped_commit_does_not_settle_a_finding(self):
        self.assertIn('F-1 is confirmed and still open', self.chain(
            (0, 1, 'findings'), (0, 3, 'clean', {'job': 'reproduce', 'verdict': 'FALSE-POSITIVE'}), (0, 2, 'clean'),
            commits='ab', dropped=1))

    def test_a_reproduction_that_proves_nothing_does_not_keep_what_a_dropped_commit_settled(self):
        self.assertIn('F-1 is confirmed and still open', self.chain(
            (0, 1, 'findings'), (0, 3, 'clean', CLOSED), (0, 2, 'clean', {'job': 'reproduce', 'verdict': 'UNVERIFIED'}),
            (0, 2, 'clean'), commits='ab', dropped=1))

    def test_what_a_dropped_commit_confirmed_stays_open(self):
        self.assertIn('F-1 is confirmed and still open', self.chain(
            (0, 1, 'clean'), (0, 3, 'findings'), (1, 2, 'clean'), commits='ab', dropped=1))

    def test_what_only_a_dropped_commit_repaired_stays_open(self):
        self.assertIn('F-1 is confirmed and still open', self.chain(
            (0, 1, 'clean'), (0, 3, 'clean', CLOSED), (1, 2, 'clean'), commits='ab', dropped=1))

    def test_a_full_read_of_a_dropped_commit_is_no_second_full_read(self):
        self.assertIn('no other session read the whole change', self.chain(
            (0, 1, 'findings'), (0, 3, 'clean'), (1, 2, 'clean', CLOSED), commits='ab', dropped=1))

    def test_a_full_read_of_a_dropped_commit_does_not_cover_a_lost_report(self):
        self.assertEqual(self.chain((0, 1, 'clean'), (0, 3, 'clean'), (1, 2, 'clean'), commits='ab', dropped=1), '')
        self.lose('pass/1')
        self.assertIn('the findings of pass/1 cannot be read', self.cli('fx', '--delivery', code=1).stderr)

    def test_a_pass_over_what_changed_since_a_dropped_commit_joins_its_read(self):
        # Rule: the read of the dropped commit and the difference to the branch together show the whole change.
        self.assertEqual(self.chain((0, 3, 'clean'), (3, 2, 'clean'), commits='ab', dropped=1), '')

    def test_a_finding_of_a_dropped_first_read_needs_a_later_full_read_of_the_final_commit(self):
        self.assertEqual(self.chain((0, 3, 'findings'), (0, 2, 'clean', CLOSED), commits='ab', dropped=0), '')

    def settled_there(self, settling):
        """Rule: a settlement on a dropped commit cannot spare the branch its second reader."""
        same = {'session': 'same'}
        self.assertIn('the full read at <3> confirmed F-1, and no other session read the whole change', self.chain(
            (0, 3, 'findings', dict(same, retain=True)), (0, 3, 'clean', settling), (3, 2, 'clean', dict(CLOSED, **same)),
            commits='ab', dropped=1))

    def test_a_finding_disproved_on_a_dropped_first_read_needs_the_second_full_read(self):
        self.settled_there({'job': 'reproduce', 'verdict': 'FALSE-POSITIVE'})

    def test_a_finding_dismissed_on_a_dropped_first_read_needs_the_second_full_read(self):
        self.settled_there({'rows': [('F-1', 'dismissed')]})

    def test_a_finding_fixed_on_a_dropped_first_read_needs_the_second_full_read(self):
        self.settled_there(CLOSED)

    def dropped_non_confirm(self, verdict, disposition):
        """Rule: a dropped commit that only disproved or deferred an unproven finding never confirmed it."""
        same = {'session': 'same', 'checked': True}
        refused = self.chain(
            (0, 3, 'clean', {'verdict': verdict, 'rows': [('F-1', disposition)], 'checked': True}),
            (0, 1, 'findings', dict(same, retain=True)),
            (0, 2, 'clean', dict(CLOSED, **same)), commits='ab', dropped=0)
        self.assertIn('the full read at <1> confirmed F-1, and no other session read the whole change', refused)

    def test_a_disproved_finding_on_a_dropped_commit_does_not_spare_a_later_reader(self):
        self.dropped_non_confirm('FALSE-POSITIVE', 'dismissed')

    def test_an_unproven_follow_up_on_a_dropped_commit_does_not_spare_a_later_reader(self):
        self.dropped_non_confirm('UNVERIFIED', 'follow-up')

    def read_before_reproduce(self, at):
        """Rule: a full read collected before confirmation did not follow the repairs, kept or dropped."""
        same = {'session': 'same', 'checked': True}
        refused = self.chain(
            (0, 1, 'findings', dict(same, retain=True, verdict='UNVERIFIED')),
            (0, 2, 'clean', {'checked': True}),
            (0, at, 'clean', {'job': 'reproduce', 'checked': True}),
            (2, 3, 'clean', dict(CLOSED, **same)), commits='abc')
        self.assertIn('the full read at <1> confirmed F-1, and no other session read the whole change', refused)

    def test_a_full_read_before_a_kept_finding_is_reproduced_at_its_commit_is_no_second_one(self):
        self.read_before_reproduce(1)

    def test_a_full_read_before_a_kept_finding_is_reproduced_later_is_no_second_one(self):
        self.read_before_reproduce(2)

    def test_a_full_read_collected_before_the_first_kept_read_confirmed_is_no_second_one(self):
        same = {'session': 'same', 'checked': True}
        refused = self.chain(
            (0, 2, 'clean', {'checked': True}),
            (0, 1, 'findings', dict(same, retain=True)),
            (2, 3, 'clean', dict(CLOSED, **same)), commits='abc')
        self.assertIn('the full read at <1> confirmed F-1, and no other session read the whole change', refused)

    def dropped_confirmed_elsewhere(self, *later):
        same = {'session': 'same'}
        first = (0, 3, 'findings', dict(same, retain=True, verdict='UNVERIFIED'))
        refused = self.chain(first, (0, 2, 'clean'), *later, commits='ab', dropped=0)
        self.assertIn('the full read at <3> confirmed F-1, and no other session read the whole change', refused)

    def test_a_full_read_before_a_dropped_finding_is_reproduced_on_the_branch_is_no_second_one(self):
        same = {'session': 'same'}
        self.dropped_confirmed_elsewhere((0, 1, 'clean', {'job': 'reproduce'}), (3, 2, 'clean', dict(CLOSED, **same)))

    def test_a_full_read_before_a_dropped_finding_is_confirmed_by_a_branch_review_is_no_second_one(self):
        same = {'session': 'same'}
        self.dropped_confirmed_elsewhere((0, 1, 'findings', {'angle': 'Security'}), (3, 2, 'clean', dict(CLOSED, **same)))

    def test_a_full_read_before_a_dropped_finding_is_planned_is_no_second_one(self):
        same = {'session': 'same'}
        self.dropped_confirmed_elsewhere(
            (3, 2, 'clean', dict(same, planned='F-1', verdict='FALSE-POSITIVE', rows=[('F-1', 'dismissed')])))

    def test_a_full_read_after_an_unproven_finding_is_planned_is_accepted(self):
        # Rule: planning before the second full read lets that read settle the finding without another pass.
        self.assertEqual(self.chain(
            (0, 3, 'findings', {'verdict': 'UNVERIFIED'}),
            (0, 2, 'clean', {'planned': 'F-1', 'verdict': 'FALSE-POSITIVE', 'rows': [('F-1', 'dismissed')]}),
            commits='ab', dropped=0), '')

    def test_replanning_a_finding_after_clearing_the_plan_needs_a_later_second_read(self):
        same = {'session': 'same'}
        self.assertIn('F-1 is confirmed and still open', self.chain(
            (0, 3, 'findings', dict(same, retain=True, verdict='UNVERIFIED', planned='F-1')),
            (0, 2, 'clean'), commits='ab', dropped=0))
        state = str(self.root / '.scratch/fx/reports/workers.sqlite')
        for args in (('--replace',), ('--finding', 'F-1')):
            done = support.run_cli(support.script('worker_lifecycle.py'), 'plan', '--state', state,
                                   '--job', 'repair', *args)
            self.assertEqual(done.returncode, 0, done.stderr)
        # Replacing cleared the earlier plan, so re-planning after pass/2 precedes no full read.
        head, base = self.git('rev-parse', 'HEAD'), self.git('rev-parse', 'HEAD~2')
        review = self.root / '.scratch/fx/reports/spec-review.md'
        report = review.with_name('pass-3.md')
        row = dict(FINDING, id='F-1', verdict='FALSE-POSITIVE', disposition='dismissed')
        report.write_text(f'---\nreview_status: clean\ndocumentation_status: passed\nreview_head: {head}\n'
                          f'review_diff_base: {base}\n---\n## Findings\n{json.dumps(row)}\n')
        support.collected_attempt(self.root, 'fx', 'pass/3', report, job='diff-review', head=head,
                                  since=base, session='same')
        self.assertIn('no other session read the whole change', self.cli('fx', '--delivery', code=1).stderr)

    def test_a_late_disproof_on_a_dropped_first_read_keeps_a_valid_second_full_read(self):
        self.assertEqual(self.chain(
            (0, 3, 'findings'), (0, 2, 'clean', CLOSED),
            (0, 3, 'clean', {'job': 'reproduce', 'verdict': 'FALSE-POSITIVE'}), commits='ab', dropped=0), '')

    def test_a_second_full_read_that_fixes_an_unproven_first_finding_is_accepted(self):
        self.assertEqual(self.chain(
            (0, 1, 'findings', {'verdict': 'UNVERIFIED'}),
            (0, 2, 'clean', {'verdict': 'UNVERIFIED', 'rows': [('F-1', 'fixed')]}), commits='ab'), '')

    def test_a_full_read_before_a_preplanned_finding_is_raised_is_no_second_one(self):
        same = {'session': 'same'}
        refused = self.chain(
            (0, 2, 'clean', {'planned': 'F-1'}),
            (0, 1, 'findings', dict(same, retain=True, verdict='UNVERIFIED')),
            (2, 3, 'clean', dict(CLOSED, **same)), commits='abc')
        self.assertIn('the full read at <1> confirmed F-1, and no other session read the whole change', refused)

    def test_a_finding_reopened_after_being_settled_at_the_first_commit_needs_a_later_second_read(self):
        same = {'session': 'same'}
        refused = self.chain(
            (0, 1, 'findings', dict(same, retain=True)),
            (0, 1, 'clean', {'job': 'reproduce', 'verdict': 'FALSE-POSITIVE'}),
            (0, 2, 'clean'),
            (0, 1, 'findings', dict(same, retain=True)),
            (2, 3, 'clean', dict(CLOSED, **same)), commits='abc')
        self.assertIn('the full read at <1> confirmed F-1, and no other session read the whole change', refused)

    def test_a_clean_first_read_does_not_skip_a_later_finished_read_after_an_incomplete_one(self):
        refused = self.chain(
            (0, 1, 'clean'),
            (0, 2, 'incomplete', {'rows': [('F-1', 'comment')]}),
            (0, 3, 'findings', {'rows': [('F-1', 'fixed'), ('F-2', 'comment')]}),
            (3, 4, 'clean', {'rows': [('F-2', 'fixed')]}), commits='abcd')
        self.assertIn('the full read at <3> confirmed F-2, and no other session read the whole change', refused)

    def test_a_named_attempt_with_an_empty_verdict_is_refused_without_crashing(self):
        self.assertEqual(self.chain((0, 1, 'clean'), commits='a'), '')
        self.change('pass/1', '$.result.verdict', None)
        self.change('e2e/fx/1', '$.result.verdict', None)
        refused = self.cli('fx', '--delivery', code=1).stderr
        self.assertIn('review_by: pass/1 returned review_status: missing, not clean', refused)
        self.assertIn('e2e_by: e2e/fx/1 returned e2e_status: missing, not passed', refused)

    def test_a_declined_autofix_review_does_not_deadlock_a_later_disproof_or_follow_up(self):
        # Rule: autofix records when it planned a finding, so declining that review never deadlocks later reads.
        binding = self.root / '.scratch/fx/reports/orchestrator.json'
        binding.parent.mkdir(parents=True, exist_ok=True)
        binding.write_text(json.dumps({'autofix': True}))
        same = {'session': 'same', 'checked': True}
        self.chain(
            (0, 1, 'findings', dict(same, retain=True, verdict='UNVERIFIED')),
            (0, 2, 'findings', {'checked': True, 'declined': True}),
            (0, 2, 'clean', {'checked': True, 'verdict': 'FALSE-POSITIVE', 'rows': [('F-1', 'dismissed')]}),
            commits='ab')
        binding.unlink()
        with closing(sqlite3.connect(self.root / '.scratch/fx/reports/workers.sqlite')) as db:
            self.assertEqual([row[0] for row in db.execute('SELECT finding FROM findings')], ['F-1'])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE kind = 'plan-findings'").fetchone()[0], 1)
        self.cli('fx', '--delivery')
        # A pre-fix state without plan-findings events still reads saved['result']['planned'] without deadlocking.
        with closing(sqlite3.connect(self.root / '.scratch/fx/reports/workers.sqlite')) as db, db:
            db.execute("DELETE FROM events WHERE kind = 'plan-findings'")
        self.cli('fx', '--delivery')

    def test_a_legacy_planned_finding_without_a_plan_event_does_not_deadlock_delivery(self):
        # Rule: a pre-plan-event state still refuses an earlier clean read, and a new full read clears it.
        same = {'session': 'same'}
        refused = self.chain(
            (0, 1, 'findings', dict(same, retain=True, verdict='UNVERIFIED')),
            (0, 2, 'clean'),
            (2, 3, 'clean', dict(same, planned='F-1', verdict='FALSE-POSITIVE', rows=[('F-1', 'dismissed')])),
            commits='abc')
        self.assertIn('no other session read the whole change', refused)
        with closing(sqlite3.connect(self.root / '.scratch/fx/reports/workers.sqlite')) as db, db:
            db.execute("DELETE FROM events WHERE kind = 'plan-findings'")
        self.assertIn('no other session read the whole change', self.cli('fx', '--delivery', code=1).stderr)
        head, base = self.git('rev-parse', 'HEAD'), self.git('rev-parse', 'HEAD~3')
        review = self.root / '.scratch/fx/reports/spec-review.md'
        report = review.with_name('remedy.md')
        report.write_text(f'---\nreview_status: clean\ndocumentation_status: passed\nreview_head: {head}\n'
                          f'review_diff_base: {base}\n---\n## Findings\n')
        support.collected_attempt(self.root, 'fx', 'remedy/1', report, job='diff-review', head=head, since=base)
        self.cli('fx', '--delivery')

    def dropped_unproven_settled(self, settling):
        same = {'session': 'same'}
        refused = self.chain(
            (0, 3, 'findings', dict(same, retain=True, verdict='UNVERIFIED')),
            (0, 3, 'clean', settling),
            (3, 2, 'clean', dict(CLOSED, **same)), commits='ab', dropped=0)
        self.assertIn('the full read at <3> confirmed F-1, and no other session read the whole change', refused)

    def test_a_dropped_disproof_of_an_unproven_finding_still_needs_the_second_full_read(self):
        self.dropped_unproven_settled({'job': 'reproduce', 'verdict': 'FALSE-POSITIVE'})

    def test_a_dropped_follow_up_of_an_unproven_finding_still_needs_the_second_full_read(self):
        self.dropped_unproven_settled({'verdict': 'UNVERIFIED', 'rows': [('F-1', 'follow-up')]})

    def reproduce_on_clean_earlier(self, verdict, *, dropped):
        # Rule: a reproduce run at an earlier clean commit does not steal `first` from the session that raised F-1.
        same = {'session': 'same', 'checked': True}
        earlier, confirming, final, commits = (3, 1, 2, 'ab') if dropped else (1, 2, 3, 'abc')
        refused = self.chain(
            (0, earlier, 'clean', {'checked': True}),
            (0, confirming, 'findings', dict(same, retain=True)),
            (0, earlier, 'clean', {'job': 'reproduce', 'verdict': verdict, 'checked': True}),
            (0, final, 'clean', dict(CLOSED, **same)), commits=commits, dropped=0 if dropped else None)
        self.assertIn(f'the full read at <{confirming}> confirmed F-1, and no other session read the whole change', refused)

    def test_an_unproven_reproduction_on_an_earlier_clean_kept_commit_does_not_spare_the_confirming_session(self):
        self.reproduce_on_clean_earlier('UNVERIFIED', dropped=False)

    def test_a_confirmed_reproduction_on_an_earlier_clean_kept_commit_does_not_spare_the_confirming_session(self):
        self.reproduce_on_clean_earlier('CONFIRMED', dropped=False)

    def test_an_unproven_reproduction_on_an_earlier_clean_dropped_commit_does_not_spare_the_confirming_session(self):
        self.reproduce_on_clean_earlier('UNVERIFIED', dropped=True)

    def test_a_confirmed_reproduction_on_an_earlier_clean_dropped_commit_does_not_spare_the_confirming_session(self):
        self.reproduce_on_clean_earlier('CONFIRMED', dropped=True)

    def test_a_confirmed_reproduction_on_the_only_full_read_still_needs_a_second_full_read(self):
        refused = self.chain(
            (0, 1, 'clean'), (0, 1, 'clean', {'job': 'reproduce'}), (1, 2, 'clean', CLOSED), commits='ab')
        self.assertIn('the full read at <1> confirmed F-1, and no other session read the whole change', refused)

    def reproduce_only_closed_later(self, *, dropped, angle=False):
        # Rule: a later full-range pass that only settles F-1 does not erase a reproduce-confirmed first read.
        same = {'session': 'same', 'checked': True}
        first = 3 if dropped else 1
        extra = ([(0, 2, 'clean', dict(CLOSED, angle='Security', checked=True)),
                  (first, 2, 'clean', dict(CLOSED, checked=True))] if angle
                 else [(0, 2, 'clean', dict(CLOSED, **same))])
        refused = self.chain(
            (0, first, 'clean', {'checked': True} if angle else dict(same, retain=True)),
            (0, first, 'clean', {'job': 'reproduce', 'checked': True}),
            *extra, commits='ab', dropped=0 if dropped else None)
        self.assertIn(f'the full read at <{first}> confirmed F-1, and no other session read the whole change', refused)

    def test_a_same_session_full_read_closing_a_reproduce_only_finding_on_a_kept_commit_is_refused(self):
        self.reproduce_only_closed_later(dropped=False)

    def test_an_angle_pass_closing_a_reproduce_only_finding_on_a_kept_commit_is_no_second_read(self):
        self.reproduce_only_closed_later(dropped=False, angle=True)

    def test_a_same_session_full_read_closing_a_reproduce_only_finding_on_a_dropped_commit_is_refused(self):
        self.reproduce_only_closed_later(dropped=True)

    def test_an_angle_pass_closing_a_reproduce_only_finding_on_a_dropped_commit_is_no_second_read(self):
        self.reproduce_only_closed_later(dropped=True, angle=True)

    def test_losing_an_earlier_clean_kept_read_does_not_spare_a_later_confirming_read(self):
        # Rule: losing an earlier clean read cannot steal `first` from the pass that confirmed F-1.
        self.assertIn('the full read at <2> confirmed F-1', self.chain(
            (0, 1, 'clean', {'checked': True}), (0, 2, 'findings', {'checked': True}),
            (2, 3, 'clean', dict(CLOSED, checked=True)), commits='abc'))
        self.lose('pass/1', 'deleted')
        self.assertIn('no other session read the whole change', self.cli('fx', '--delivery', code=1).stderr)

    def test_losing_an_earlier_clean_dropped_read_does_not_spare_a_later_confirming_read(self):
        same = {'session': 'same', 'checked': True}
        self.assertIn('the full read at <1> confirmed F-1', self.chain(
            (0, 3, 'clean', {'checked': True}), (0, 1, 'findings', dict(same, retain=True)),
            (0, 2, 'clean', dict(CLOSED, **same)), commits='ab', dropped=0))
        self.lose('pass/1', 'deleted')
        self.assertIn('no other session read the whole change', self.cli('fx', '--delivery', code=1).stderr)

    def test_losing_an_unproven_first_read_does_not_backdate_a_later_confirmation(self):
        same = {'session': 'same', 'checked': True}
        self.assertIn('no other session read the whole change', self.chain(
            (0, 1, 'findings', dict(same, retain=True, verdict='UNVERIFIED')),
            (0, 2, 'clean', {'checked': True}),
            (0, 1, 'clean', {'job': 'reproduce', 'checked': True}),
            (2, 3, 'clean', dict(CLOSED, **same)), commits='abc'))
        self.lose('pass/1', 'deleted')
        self.assertIn('no other session read the whole change', self.cli('fx', '--delivery', code=1).stderr)

    def test_losing_an_earlier_unproven_reproduction_does_not_backdate_a_later_confirmation(self):
        same = {'session': 'same', 'checked': True}
        self.assertIn('no other session read the whole change', self.chain(
            (0, 1, 'findings', dict(same, retain=True, verdict='UNVERIFIED')),
            (0, 1, 'clean', {'job': 'reproduce', 'verdict': 'UNVERIFIED', 'checked': True}),
            (0, 2, 'clean', {'checked': True}),
            (0, 2, 'clean', {'job': 'reproduce', 'checked': True}),
            (2, 3, 'clean', dict(CLOSED, **same)), commits='abc'))
        self.lose('pass/2', 'deleted')
        self.assertIn('no other session read the whole change', self.cli('fx', '--delivery', code=1).stderr)

    def test_losing_an_earlier_clean_angle_does_not_backdate_a_later_confirmation(self):
        same = {'session': 'same', 'checked': True}
        self.assertIn('no other session read the whole change', self.chain(
            (0, 1, 'findings', dict(same, retain=True, verdict='UNVERIFIED')),
            (0, 1, 'clean', {'angle': 'Standards', 'checked': True}),
            (0, 2, 'clean', {'checked': True}),
            (0, 2, 'clean', {'job': 'reproduce', 'checked': True}),
            (2, 3, 'clean', dict(CLOSED, **same)), commits='abc'))
        self.lose('pass/2', 'deleted')
        self.assertIn('no other session read the whole change', self.cli('fx', '--delivery', code=1).stderr)

    def test_losing_both_an_earlier_clean_read_and_a_later_reproduction_still_refuses_same_session_close(self):
        same = {'session': 'same'}
        self.assertIn('no other session read the whole change', self.chain(
            (0, 1, 'clean'),
            (0, 2, 'findings', dict(same, retain=True, verdict='UNVERIFIED')),
            (0, 2, 'clean', {'job': 'reproduce'}),
            (0, 3, 'clean', dict(same, verdict='FALSE-POSITIVE', rows=[('F-1', 'dismissed')])), commits='abc'))
        self.lose('pass/1', 'deleted')
        self.lose('pass/3', 'deleted')
        self.assertIn('no other session read the whole change', self.cli('fx', '--delivery', code=1).stderr)

    def paired_clean_and_reproduce_loss(self, first_lost, second_lost):
        # Rule (issue #112): paired loss of an earlier clean review and an assigned reproduce report cannot let the
        # retained session act as its own second reader, in either deletion order.
        refused = self.chain(
            (0, 1, 'clean', dict(checked=True)),
            (0, 2, 'clean', dict(checked=True, session='same', retain=True)),
            (0, 2, 'clean', dict(checked=True, job='reproduce')),
            (0, 3, 'clean', dict(CLOSED, checked=True, session='same')),
            commits='abc')
        self.assertIn('the full read at <2> confirmed F-1', refused)
        self.lose(first_lost, 'deleted')
        self.assertIn('no other session read the whole change', self.cli('fx', '--delivery', code=1).stderr)
        self.lose(second_lost, 'deleted')
        self.assertIn('no other session read the whole change', self.cli('fx', '--delivery', code=1).stderr)

    def test_losing_a_clean_read_then_an_assigned_reproduction_keeps_the_second_read_obligation(self):
        self.paired_clean_and_reproduce_loss('pass/1', 'pass/3')

    def test_losing_an_assigned_reproduction_then_a_clean_read_keeps_the_second_read_obligation(self):
        self.paired_clean_and_reproduce_loss('pass/3', 'pass/1')

    def test_losing_a_clean_read_and_an_assigned_reproduction_permits_a_fresh_final_session(self):
        # Control for issue #112: when a fresh session performs the final full read, paired loss stays permitted.
        self.assertEqual(self.chain(
            (0, 1, 'clean', dict(checked=True)),
            (0, 2, 'clean', dict(checked=True, session='same', retain=True)),
            (0, 2, 'clean', dict(checked=True, job='reproduce')),
            (0, 3, 'clean', dict(CLOSED, checked=True)),
            commits='abc'), '')
        self.lose('pass/1', 'deleted')
        self.lose('pass/3', 'deleted')
        self.cli('fx', '--delivery')

    def test_a_legacy_planned_finding_stays_accepted_when_a_later_delta_repeats_the_disproof(self):
        # Rule: legacy fallback picks the first held settlement after opening, so a later delta repeating it stays valid.
        disproved = {'verdict': 'FALSE-POSITIVE', 'rows': [('F-1', 'dismissed')]}
        self.assertEqual(self.chain(
            (0, 1, 'findings', {'verdict': 'UNVERIFIED'}),
            (0, 2, 'clean', dict(disproved, planned='F-1')),
            (2, 3, 'clean', disproved), commits='abc'), '')
        with closing(sqlite3.connect(self.root / '.scratch/fx/reports/workers.sqlite')) as db, db:
            db.execute("DELETE FROM events WHERE kind = 'plan-findings'")
        self.cli('fx', '--delivery')

    def read_too_early(self, earliest, *confirming):
        """Rule: a read collected before the finding was confirmed on the dropped commit does not follow its repair,
        whatever else was collected there before."""
        self.assertIn('the full read at <3> confirmed F-1, and no other session read the whole change', self.chain(
            earliest, (0, 2, 'clean'), *confirming, (0, 2, 'clean', dict(CLOSED, session='same')), commits='ab', dropped=0))

    def test_a_full_read_between_a_check_and_the_finding_of_a_dropped_commit_is_no_second_one(self):
        self.read_too_early((0, 3, 'clean', {'job': 'e2e-gate'}), (0, 3, 'findings', {'session': 'same', 'retain': True}))

    def test_a_full_read_between_a_clean_angle_and_the_finding_of_a_dropped_commit_is_no_second_one(self):
        self.read_too_early((0, 3, 'clean', {'angle': 'Standards'}), (0, 3, 'findings', {'session': 'same', 'retain': True}))

    def test_a_late_report_of_a_dropped_commit_that_names_no_finding_asks_for_no_new_read(self):
        self.assertEqual(self.chain((0, 3, 'findings'), (0, 2, 'clean', CLOSED), (0, 3, 'clean', {'angle': 'Standards'}),
                                    commits='ab', dropped=0), '')

    def test_a_full_read_between_an_unproven_finding_and_its_proof_on_a_dropped_commit_is_no_second_one(self):
        self.read_too_early((0, 3, 'findings', {'verdict': 'UNVERIFIED', 'session': 'same', 'retain': True}),
                            (0, 3, 'clean', {'job': 'reproduce'}))

    def test_the_second_reader_after_a_dropped_first_read_may_read_again(self):
        # Rule: the dropped read was the first, so what the second reader confirms asks for no third one.
        same = {'session': 'same'}
        self.assertEqual(self.chain(
            (0, 3, 'findings'), (0, 1, 'findings', dict(same, retain=True, rows=[('F-1', 'fixed'), ('F-2', 'comment')])),
            (0, 2, 'clean', dict(same, rows=[('F-1', 'fixed'), ('F-2', 'fixed')])), commits='ab', dropped=0), '')

    def test_a_full_read_below_the_final_commit_does_not_follow_a_dropped_first_read(self):
        self.assertIn('<3> is no longer in the branch, so that read is of <2>', self.chain(
            (0, 3, 'findings'), (0, 1, 'clean', CLOSED), (1, 2, 'clean'), commits='ab', dropped=0))

    def test_a_full_read_before_a_dropped_first_finding_is_no_second_full_read(self):
        same = {'session': 'same'}
        self.assertIn('no other session read the whole change', self.chain(
            (0, 2, 'clean'), (0, 3, 'findings', dict(same, retain=True)), (0, 2, 'clean', dict(CLOSED, **same)),
            commits='ab', dropped=0))

    def test_a_full_read_before_the_one_that_confirmed_a_finding_is_no_second_full_read(self):
        # Rule: the second full read follows the repairs.
        self.assertIn('the full read at <2> confirmed F-1, and no other session read the whole change', self.chain(
            (0, 1, 'clean'), (0, 2, 'findings'), (2, 3, 'clean', CLOSED)))

    def test_a_full_read_after_the_one_that_confirmed_a_finding_is_the_second(self):
        self.assertEqual(self.chain((0, 1, 'clean'), (0, 2, 'findings'), (0, 3, 'clean', CLOSED)), '')

    def change(self, name, path, value):
        """Change one value of an attempt in the workstream's state, as an older version or damage would leave it."""
        with closing(sqlite3.connect(self.root / '.scratch/fx/reports/workers.sqlite')) as db, db:
            db.execute('UPDATE attempts SET data = json_set(data, ?, json(?)) WHERE id = ?', (path, json.dumps(value), name))

    def test_a_repair_without_findings_settles_nothing(self):
        self.repaired('repaired', *BY_HAND)
        self.change('fix/1', '$.result.findings', None)
        self.assertIn('F-1 is confirmed and still open', self.cli('fx', '--delivery', code=1).stderr)

    def test_a_review_with_an_empty_verdict_is_no_read(self):
        self.assertEqual(self.chain((0, 1, 'clean'), (1, 2, 'clean'), commits='ab'), '')
        self.change('pass/1', '$.result.verdict', None)
        self.assertIn('no collected passes join', self.cli('fx', '--delivery', code=1).stderr)

    def test_a_review_with_a_blank_angle_is_no_read_of_the_whole_range(self):
        self.assertEqual(self.chain((0, 1, 'clean'), commits='a'), '')
        self.change('pass/1', '$.angle', '  ')
        self.assertIn('no attempt with the angle `all` or `sweep`', self.cli('fx', '--delivery', code=1).stderr)

    def test_an_unproven_finding_closed_as_fixed_needs_the_second_full_read(self):
        unproven = {'verdict': 'UNVERIFIED'}
        refused = self.chain((0, 1, 'findings', unproven), (1, 2, 'clean', dict(CLOSED, **unproven)), commits='ab')
        self.assertIn('the full read at <1> confirmed F-1, and no other session read the whole change', refused)

    def test_losing_the_evidence_does_not_settle_a_confirmed_finding(self):
        refused = self.chain((0, 1, 'findings'), (0, 2, 'clean', {'verdict': 'UNVERIFIED', 'rows': [('F-1', 'comment')]}),
                             commits='ab')
        self.assertIn('F-1 is confirmed and still open', refused)

    def test_rows_collection_accepted_fail_delivery_without_the_second_full_read(self):
        # Rule: what collection accepts is what the gate reads; nothing here is stubbed.
        refused = self.chain((0, 1, 'findings', {'checked': True}), (1, 2, 'clean', dict(CLOSED, checked=True)), commits='ab')
        self.assertIn('no other session read the whole change', refused)

    def test_rows_collection_accepted_pass_delivery_with_the_second_full_read(self):
        checked = {'checked': True}
        self.assertEqual(self.chain((0, 1, 'findings', checked), (0, 2, 'clean', dict(CLOSED, checked=True)),
                                    (2, 3, 'clean', checked)), '')

    def test_another_reader_of_the_first_commit_does_not_make_its_author_a_second_reader(self):
        refused = self.chain((0, 1, 'findings', {'session': 'same', 'retain': True}), (0, 1, 'clean'),
                             (0, 2, 'clean', dict(CLOSED, session='same')), commits='ab')
        self.assertIn('no other session read the whole change', refused)

    def test_a_finding_an_angle_confirmed_needs_the_second_full_read(self):
        # Rule: a split review is one read, whose angles confirm for it.
        refused = self.chain((0, 1, 'findings', {'angle': 'Security'}), (0, 1, 'clean', {'angle': 'sweep'}),
                             (1, 2, 'clean', CLOSED), commits='ab')
        self.assertIn('no other session read the whole change', refused)

    def test_a_finding_the_sweep_dismissed_needs_no_second_full_read(self):
        self.assertEqual(self.chain((0, 1, 'findings', {'angle': 'Security'}),
                                    (0, 1, 'clean', {'angle': 'sweep', 'rows': [('F-1', 'dismissed')]}), commits='a'), '')

    def test_delivery_refuses_a_gap_between_passes(self):
        refused = self.chain((0, 1, 'clean'), (2, 3, 'clean'))
        self.assertEqual(refused, 'fx: review_by: pass/2 was assigned <2>..<3>, and no collected passes join <0> to <2>: '
                         'review the commits between, or the whole change from <0> when its merge base '
                         'moved\n')

    def test_a_state_an_older_version_wrote_is_refused_with_a_reason(self):
        self.assertEqual(self.chain((0, 1, 'clean'), commits='a'), '')
        with closing(sqlite3.connect(self.root / '.scratch/fx/reports/workers.sqlite')) as db:
            db.execute('DROP TABLE findings')
        self.assertIn('(no such table: findings): they need a new full read', self.cli('fx', '--delivery', code=1).stderr)

    def test_abbreviated_commits_join_like_full_ones(self):
        self.assertEqual(self.chain((0, 1, 'clean', {'short': 12}), (1, 2, 'clean', {'short': 12}), (2, 3, 'clean')), '')

    def test_a_pass_collected_at_another_commit_than_it_was_assigned_joins_nothing(self):
        refused = self.chain((0, 2, 'clean', {'assigned': 1}), (2, 3, 'clean'))
        self.assertIn('no collected passes join <0> to <2>', refused)

    def test_a_pass_that_left_the_documentation_gate_unfinished_joins_nothing(self):
        refused = self.chain((0, 1, 'clean', {'documentation': 'incomplete'}), (1, 2, 'clean'), commits='ab')
        self.assertIn('no collected passes join <0> to <1>', refused)

    def test_a_declined_review_is_no_evidence(self):
        self.assertEqual(self.chain((0, 1, 'clean', {'declined': True}), commits='a'),
                         'fx: review_by: pass/1 was declined\n')

    def test_an_angle_a_declined_or_an_incomplete_pass_joins_nothing(self):
        refused = self.chain((0, 1, 'clean', {'angle': 'Security'}), (0, 1, 'clean', {'declined': True}),
                             (0, 1, 'incomplete'), (1, 2, 'clean'), commits='ab')
        self.assertIn('no collected passes join <0> to <1>', refused)

    def test_the_last_round_has_a_pass_that_answers_for_every_finding(self):
        # Rule: collection holds only an `all` or `sweep` pass to the findings still open, so one must end the chain.
        refused = self.chain((0, 1, 'clean', {'angle': 'Security'}), commits='a')
        self.assertIn('review_by: no attempt with the angle `all` or `sweep` was assigned <1>', refused)

    def test_delivery_refuses_a_finding_another_pass_left_open_at_the_reviewed_commit(self):
        # Rule: a finding is open until the last pass to list it, by commit and then collection, settles it.
        opened = 'fx: review_by: F-1 is confirmed and still open: a pass at <{}> must settle it\n'
        self.assertIn(opened.format(1), self.chain((0, 1, 'clean', CLOSED), (0, 1, 'findings'), commits='a'))

    def test_delivery_refuses_a_finding_collected_late_or_left_by_an_incomplete_pass(self):
        opened = 'F-9 is confirmed and still open: a pass at <2> must settle it'
        refused = self.chain((0, 1, 'clean'), (0, 2, 'clean'), (0, 1, 'findings', {'angle': 'Security', 'rows': [('F-9', 'comment')]}),
                             (1, 2, 'incomplete', {'rows': [('F-8', 'blocked')]}), commits='ab')
        self.assertIn(opened, refused)
        self.assertIn(opened.replace('F-9', 'F-8'), refused)

    def test_a_late_report_of_an_earlier_commit_does_not_reopen_what_a_later_one_closed(self):
        self.assertEqual(self.chain((0, 1, 'findings'), (0, 2, 'clean', CLOSED), (0, 1, 'findings'), commits='ab'), '')

    def test_a_pass_that_closes_a_finding_at_the_same_commit_settles_it(self):
        self.assertEqual(self.chain((0, 1, 'findings'), (0, 1, 'clean', {'rows': [('F-1', 'dismissed')]}), commits='a'), '')

    def test_a_moved_merge_base_needs_a_full_read_again(self):
        # Rule: a pass from an earlier merge base is no full read of the change as it stands.
        self.write_ticket('fx/01', 'done')
        old = self.commit('start')
        self.git('checkout', '-b', 'feat/fx')
        first = self.commit('work')
        self.git('checkout', 'main')
        start = self.commit('main moved')
        self.git('checkout', 'feat/fx')
        self.git('merge', '-q', '--no-edit', 'main')
        head = self.git('rev-parse', 'HEAD').strip()
        review, evidence = self.deliver('fx', 'feat/fx', start, head, workers=False)
        support.collected_attempt(self.root, 'fx', 'e2e/fx/1', review, job='e2e-gate', head=head)
        for name, since, to in (('old', old, first), ('review/fx/1', first, head), ('again', start, head)):
            report = review.with_name(f"{name.replace('/', '-')}.md")
            report.write_text(evidence.replace(f'review_head: {head}', f'review_head: {to}'))
            support.collected_attempt(self.root, 'fx', name, report, job='diff-review', head=to, since=since)
        self.assertIn(f'no collected passes join {start} to {first}', self.cli('fx', '--delivery', code=1).stderr)
        review.write_text(evidence.replace('review_by: review/fx/1', 'review_by: again'))
        self.cli('fx', '--delivery')

    def test_delivery_names_the_merge_base_the_report_must_record(self):
        self.write_ticket('fx/01', 'done')
        start = self.commit('start')
        self.git('checkout', '-b', 'feat/fx')
        previous = self.commit('initial review')
        head = self.commit('repair delta')
        review, evidence = self.deliver('fx', 'feat/fx', start, head, workers=False)
        review.write_text(evidence.replace(f'review_diff_base: {start}', f'review_diff_base: {previous}'))
        support.collected_attempt(self.root, 'fx', 'review/fx/1', review, job='diff-review', head=head)
        support.collected_attempt(self.root, 'fx', 'e2e/fx/1', review, job='e2e-gate', head=head)
        refused = self.cli('fx', '--delivery', code=1).stderr
        self.assertIn(f'review_diff_base: {previous} is not the merge base', refused)
        self.assertIn(f'record {start}; when it moved, the review starts again with a full read', refused)

    def test_delivery_requires_the_crew_profile_to_name_the_workstream(self):
        self.write_ticket('fx/01', 'done')
        start = self.commit('start')
        self.git('checkout', '-b', 'feat/fx')
        head = self.commit('reviewed work')
        self.deliver('fx', 'feat/fx', start, head, crew=False)
        refused = self.cli('fx', '--delivery', code=1).stderr
        self.assertIn('.scratch/crew.md', refused)
        self.assertIn('handoff', refused)
        self.assertIn('record and learn', refused)
        profile = self.root / '.scratch/crew.md'
        profile.write_text('# Crew\n- fxtra: builder\n')
        self.assertIn('.scratch/crew.md', self.cli('fx', '--delivery', code=1).stderr)
        profile.write_text('# Crew\n- fx: builder\n')
        self.cli('fx', '--delivery')

    def test_delivery_requires_the_dispatch_reports_candidate_adr_section(self):
        # Rule: a workstream delivers only once its dispatch report lists its candidate ADRs.
        self.write_ticket('fx/01', 'done')
        start = self.commit('start')
        self.git('checkout', '-b', 'feat/fx')
        head = self.commit('reviewed work')
        self.deliver('fx', 'feat/fx', start, head, adrs=None)
        dispatch = '.scratch/fx/reports/dispatch.md'
        expected = ('has no `## Candidate ADRs` section: list each ledger row that qualifies as a candidate ADR on a '
                    "line naming its ID, or write `None: <reason>` (runtime/domain/adr.md, deliver a workstream's "
                    'decisions)')
        refused = self.cli('fx', '--delivery', code=1).stderr
        self.assertIn(f'{dispatch} {expected}', refused)
        (self.root / dispatch).write_text('# fx dispatch\n\n## Workers\n\n- review/fx/1\n')
        self.assertIn(f'{dispatch} {expected}', self.cli('fx', '--delivery', code=1).stderr)
        (self.root / dispatch).write_text('# fx dispatch\n\n## Candidate ADRs\n\nNone: nothing outlives the fix.\n')
        self.cli('fx', '--delivery')

    def test_a_candidate_adr_section_without_candidates_needs_its_reason(self):
        # Rule: a list with no candidate counts only as `None: <reason>`; the reason is the judgement the step asks
        # for, so a bare None or an empty section is refused.
        self.write_ticket('fx/01', 'done')
        start = self.commit('start')
        self.git('checkout', '-b', 'feat/fx')
        head = self.commit('reviewed work')
        expected = ('.scratch/fx/reports/dispatch.md lists no candidate ADR: name each qualifying ledger row by its ID, '
                    'or give the reason none qualifies as `None: <reason>`')
        for body in ('', 'None', 'None.', '- None:', 'nothing'):
            with self.subTest(body=body):
                self.deliver('fx', 'feat/fx', start, head, adrs=body)
                self.assertIn(expected, self.cli('fx', '--delivery', code=1).stderr)
        for body in ('None: the fix changes no interface and no rule later work follows.',
                     '- None — a one-line fix nobody builds on.'):
            with self.subTest(body=body):
                self.deliver('fx', 'feat/fx', start, head, adrs=body)
                self.cli('fx', '--delivery')

    def test_each_candidate_adr_names_the_ledger_row_it_comes_from(self):
        # Rule: a candidate counts only when its line names the ID of a row in the workstream's ledger, the decision it
        # would record (runtime/domain/adr.md: "with the row it comes from").
        self.write_ticket('fx/01', 'done')
        start = self.commit('start')
        self.git('checkout', '-b', 'feat/fx')
        head = self.commit('reviewed work')
        ledger = self.root / '.scratch/fx/ledger.md'
        for body in ('- A2: workers run in a sandbox, approved as ADR 0022', '- U1 and A2: one decision, unanswered',
                     '* FU-1: declined by the user'):
            with self.subTest(body=body, ledger=False):
                self.deliver('fx', 'feat/fx', start, head, adrs=body)
                self.assertIn(f'.scratch/fx/reports/dispatch.md: candidate `{body[2:]}` names no row ID of '
                              f'{ledger.resolve()} (it does not exist)', self.cli('fx', '--delivery', code=1).stderr)
        ledger.write_text('# fx ledger\n\n## User decisions\n\n| # | Decision | Date |\n|---|---|---|\n'
                          '| U1 (user) | "Fix it" | 2026-11-15 |\n\n## Agent decisions\n\n| # | Decision | Hinge | Rejected |\n'
                          '|---|---|---|---|\n| A2 | Sandbox the server | F1 | Rules only |\n| FU-1 | Follow-up | x | |\n')
        # A candidate's indented context lines, a numbered list, sub-headings that group candidates
        # and a later section are not candidates of their own.
        for body in ('- A2: workers run in a sandbox, approved as ADR 0022', '- U1 and A2: one decision, unanswered',
                     '* FU-1: declined by the user', '- A2: the sandbox\n  - because a shell writes anywhere\n  - not U9',
                     '1. A2: the sandbox\n2) U1: the fix', '### Approved\n\n- A2: the sandbox\n\n### Declined\n\n+ FU-1',
                     '- A2: the sandbox\n\n## Workers\n\n- review/fx/1'):
            with self.subTest(body=body, ledger=True):
                self.deliver('fx', 'feat/fx', start, head, adrs=body)
                self.cli('fx', '--delivery')
        for body, entry in (('- the sandbox decision', 'the sandbox decision'), ('- A9: not a row', 'A9: not a row'),
                            ('- U12: a longer ID than a row', 'U12: a longer ID than a row'),
                            ('- #: the header row', '#: the header row'), ('- ---: a separator', '---: a separator'),
                            ('### Approved\n\n- A2: the sandbox\n#tag\n### Declined\n\n- U9: not a row', 'U9: not a row')):
            with self.subTest(body=body):
                self.deliver('fx', 'feat/fx', start, head, adrs=body)
                self.assertIn(f'.scratch/fx/reports/dispatch.md: candidate `{entry}` names no row ID of '
                              f'{ledger.resolve()}\n', self.cli('fx', '--delivery', code=1).stderr + '\n')

    def delivered_fx(self, *bind, **fields):
        """fx bound by host-1 with `bind`, its one ticket done and delivered with no readiness attempt."""
        self.write_ticket('fx/01', 'done')
        start = self.commit('start')
        self.git('checkout', '-b', 'feat/fx')
        head = self.commit('reviewed work')
        self.bind('fx', 'host-1', *bind)
        review, _ = self.deliver('fx', 'feat/fx', start, head, readiness=False, **fields)
        return review, start

    def test_autofix_with_no_e2e_needs_no_readiness(self):
        # Rule: a dispatch that planned no E2E needs no readiness attempt, for a builder's result or for delivery.
        from jsonschema import Draft202012Validator
        review, start = self.delivered_fx('--autofix', '--no-e2e', 'no observable path', autofix=True)
        self.cli('fx', '--delivery')
        support.collected_attempt(self.root, 'fx', 'ticket-1/1', review, head=start)
        binding = json.loads((self.root / '.scratch/fx/reports/orchestrator.json').read_text())
        Draft202012Validator(json.loads((support.ROOT / 'schemas/orchestrator.schema.json').read_text())).validate(binding)
        self.assertEqual((binding['e2e_planned'], binding['no_e2e_reason']), (False, 'no observable path'))
        self.bind('fx', 'host-1', '--no-e2e', 'no autofix', code=2)
        self.bind('fx', 'host-1', '--autofix', '--no-e2e', ' ', code=2)

    def test_standalone_review_autofix_after_non_autofix_dispatch_not_deadlocked(self):
        # Rule: readiness follows what dispatch bound, never a later review's own `autofix`.
        self.delivered_fx(autofix=True)
        self.cli('fx', '--delivery')

    def test_delivery_rejects_failed_or_cancelled_readiness(self):
        # Rule: only a completed readiness attempt satisfies a dispatch that planned E2E.
        review, start = self.delivered_fx('--autofix', autofix=True)
        for status in ('failed', 'cancelled'):
            support.collected_attempt(self.root, 'fx', f'{status}/1', review, job='readiness', head=start, status=status)
            self.assertIn('readiness', self.cli('fx', '--delivery', code=1).stderr, status)
        support.collected_attempt(self.root, 'fx', 'completed/1', review, job='readiness', head=start)
        self.cli('fx', '--delivery')

    def test_delivery_under_autofix_requires_a_collected_readiness_attempt(self):
        # A binding written before `e2e_planned` existed counts as planning E2E.
        self.write_ticket('fx/01', 'done')
        start = self.commit('start')
        self.git('checkout', '-b', 'feat/fx')
        head = self.commit('reviewed work')
        self.deliver('fx', 'feat/fx', start, head, autofix=True, readiness=False)
        (self.root / '.scratch/fx/reports/orchestrator.json').write_text(
            json.dumps({'pane': 'p1', 'sessions': ['host-1'], 'autofix': True}))
        refused = self.cli('fx', '--delivery', code=1).stderr
        self.assertIn('readiness', refused)
        self.assertIn('Setup', refused)
        support.collected_attempt(self.root, 'fx', 'readiness/fx', self.root / '.scratch/fx/reports/spec-review.md',
                                  job='readiness', head=start)
        self.cli('fx', '--delivery')

    def test_delivery_without_autofix_needs_no_readiness_attempt(self):
        self.write_ticket('fx/01', 'done')
        start = self.commit('start')
        self.git('checkout', '-b', 'feat/fx')
        head = self.commit('reviewed work')
        self.deliver('fx', 'feat/fx', start, head, readiness=False)
        self.cli('fx', '--delivery')

    def test_delivery_requires_the_named_review_attempt_to_be_a_diff_review(self):
        self.write_ticket('fx/01', 'done')
        start = self.commit('start')
        self.git('branch', 'feat/fx')
        self.git('checkout', 'feat/fx')
        head = self.commit('reviewed work')
        review, evidence = self.deliver('fx', 'feat/fx', start, head, workers=False)
        support.collected_attempt(self.root, 'fx', 'review/fx/1', review, job='e2e-gate', head=head)
        support.collected_attempt(self.root, 'fx', 'e2e/fx/1', review, job='e2e-gate', head=head)
        refused = self.cli('fx', '--delivery', code=1).stderr
        self.assertEqual(refused, 'fx: review_by: review/fx/1 is not a diff-review attempt\n')

    def test_a_workstream_run_on_main_is_delivered_from_main_and_releases_its_dependents(self):
        self.write_ticket('onmain/01', 'done')
        self.write_ticket('later/01', blocked='onmain/01', touches='docs')
        self.write_ticket('later/02', blocked='onmain/01', touches='tests')
        start = self.commit('start')
        head = self.commit('ticket work on main')
        review, evidence = self.deliver('onmain', 'main', start, head)
        self.cli('onmain', '--delivery')
        assert self.ready_names('later') == ['later/01', 'later/02']
        self.git('branch', 'feat/later', start)
        self.deliver('later', 'main', start, start)
        self.commit('later/01 lands on main')
        self.cli('onmain', '--delivery')
        assert self.ready_names('later') == ['later/01', 'later/02']
        # A report naming no branch, or one that is no branch, records its branch deleted with every reviewed head in
        # main. That waives only the branch: every other check still applies, and it releases no dependent.
        for branch in ('', 'workstream_branch: main~1\n'):
            gone = evidence.replace('workstream_branch: main\n', branch)
            review.write_text(gone)
            self.cli('onmain', '--delivery')
            assert self.ready_names('later') == []
            review.write_text(gone.replace('review_by: review/onmain/1', 'review_by: review/onmain/9'))
            self.assertEqual(self.cli('onmain', '--delivery', code=1).stderr,
                             'onmain: review_by: review/onmain/9 names no collected worker attempt\n')
        review.write_text(evidence)
        later_review, later_evidence = self.deliver('later', 'main', start, start)
        later_review.write_text(later_evidence.replace('workstream_branch: main', 'workstream_branch: main~1'))
        assert self.ready_names('later') == []
        later_review.write_text(later_evidence)
        unreviewed = review.read_text().replace('workstream_branch: main~1', 'workstream_branch: main')
        review.write_text(unreviewed.replace(head, start))
        self.cli('onmain', '--delivery', code=1)

    def test_a_ticket_behind_two_other_workstreams_waits_for_both_to_integrate(self):
        # A pass keeps one integration verdict per pair of workstreams, so one blocker's verdict never stands for another's.
        self.write_ticket('onmain/01', 'done')
        self.write_ticket('other/01', 'done')
        self.write_ticket('later/01', blocked='onmain/01, other/01', touches='docs')
        self.write_ticket('later/02', blocked='onmain/01', touches='tests')
        start = self.commit('start')
        head = self.commit('ticket work on main')
        self.deliver('onmain', 'main', start, head)
        assert self.ready_names('later') == ['later/02']

    def merged_on_remote(self, slug, on_remote=True):
        """A workstream whose branch is deleted, reviewed and E2E passed at the head of feat/<slug>, which a bare remote's
        main holds (when on_remote) while local main stays at the start and has never fetched."""
        self.write_ticket(f'{slug}/01', 'done')
        start = self.commit('start')
        self.git('switch', '-q', '-c', f'feat/{slug}')
        head = self.commit('workstream work')
        self.git('switch', '-q', 'main')
        remote = self.root.parent / f'{self.root.name}-remote.git'
        subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', str(remote)], check=True)
        self.addCleanup(shutil.rmtree, remote, ignore_errors=True)
        self.git('remote', 'add', 'origin', str(remote))
        self.git('push', '-q', 'origin', f'{head if on_remote else start}:refs/heads/main')
        self.deliver(slug, f'feat/{slug}', start, head)
        self.git('branch', '-D', f'feat/{slug}')
        return start, head

    def test_the_board_reads_the_remote_tracking_main_and_never_fetches(self):
        # The stop-hook checks run under a 20 s budget, so a finished check reads refs/remotes/origin/main as the repo
        # has it: heads the remote holds but the tracking ref lacks are not finished, and the ref stays as it was.
        start, head = self.merged_on_remote('fx')
        assert self.git('rev-parse', 'main') == start  # local main is stale; only the tracking ref can show the heads
        self.git('update-ref', 'refs/remotes/origin/main', start)
        with patch.object(nt, 'ROOT', self.root), patch.object(nt, 'ISSUES', self.root / '.scratch'):
            assert nt.finished('fx') is False
        assert self.git('rev-parse', 'refs/remotes/origin/main') == start
        self.git('update-ref', 'refs/remotes/origin/main', head)
        with patch.object(nt, 'ROOT', self.root), patch.object(nt, 'ISSUES', self.root / '.scratch'):
            assert nt.finished('fx') is True

    def test_delivery_of_a_deleted_branch_whose_heads_are_in_no_main_says_to_update_local_main(self):
        # Rule: with the branch gone and the reviewed heads in neither local nor the remote's main, delivery says to
        # update local main from the remote, and never suggests making the branch again.
        self.merged_on_remote('fx', on_remote=False)
        refused = self.cli('fx', '--delivery', code=1).stderr
        assert refused == (f'fx: workstream branch feat/fx is not an existing branch, and its review_head and e2e_head are '
                           f'in no main; update local main from the remote (`git -C {self.root.resolve()} fetch origin main`, '
                           f'then fast-forward main to origin/main)\n'), refused
        assert 'recreat' not in refused and 'git branch' not in refused, refused

    def test_delivery_names_each_field_that_fails(self):
        # Rule: a repair committed after review leaves review_head stale against the workstream head, and
        # E2E never ran; the gate names each failing field, not only the workstream, and what clears a stale head: a
        # review there, and a passing E2E run there that reruns only what the newer commits can affect.
        self.write_ticket('fx/01', 'done')
        start = self.commit('start')
        self.git('switch', '-q', '-c', 'feat/fx')
        reviewed = self.commit('reviewed work')
        repaired = self.commit('repair after review')
        self.git('switch', '-q', 'main')
        review, evidence = self.deliver('fx', 'feat/fx', start, reviewed)
        review.write_text(evidence.replace('e2e_status: passed', 'e2e_status: not-run')
                          .replace(f'e2e_head: {reviewed}', 'e2e_head: none')
                          .replace('e2e_by: e2e/fx/1', 'e2e_by: none'))
        refused = self.cli('fx', '--delivery', code=1).stderr
        assert sorted(refused.splitlines()) == sorted([
            f'fx: review_head: {reviewed} is stale against feat/fx head {repaired}, so have '
            'that head reviewed, as the review levels say, and name its reviewer attempts in review_by',
            'fx: e2e_status: not-run (needs passed)',
            f'fx: e2e_head: none is stale against feat/fx head {repaired}, so name in e2e_by a passing E2E run at that '
            'head, rerunning only the checks the commits since the last run can affect',
            'fx: e2e_by: none names no worker run']), refused

    def test_delivery_takes_each_status_from_the_worker_that_returned_it(self):
        self.write_ticket('fx/01', 'done')
        start = self.commit('start')
        self.git('switch', '-q', '-c', 'feat/fx')
        head = self.commit('reviewed work')
        self.git('switch', '-q', 'main')
        review, evidence = self.deliver('fx', 'feat/fx', start, head, workers=False)
        refused = self.cli('fx', '--delivery', code=1).stderr
        assert 'fx: review_by: review/fx/1 names no collected worker attempt' in refused, refused
        assert 'fx: e2e_by: e2e/fx/1 names no collected worker attempt or check run' in refused, refused
        # The reviewer and the E2E worker each returned their own report, with their own verdicts.
        reviewer = review.with_name('review-1.md')
        reviewer.write_text(evidence.replace('review_status: clean', 'review_status: findings'))
        support.collected_attempt(self.root, 'fx', 'review/fx/1', reviewer, job='diff-review', head=head)
        verifier = review.with_name('e2e-1.md')
        verifier.write_text(evidence.replace('e2e_status: passed', 'e2e_status: failed'))
        support.collected_attempt(self.root, 'fx', 'e2e/fx/1', verifier, job='e2e-gate', head=head)
        refused = self.cli('fx', '--delivery', code=1).stderr
        assert sorted(refused.splitlines()) == sorted([
            'fx: review_by: review/fx/1 returned review_status: findings, not clean',
            'fx: e2e_by: e2e/fx/1 returned e2e_status: failed, not passed']), refused
        # Rewriting those reports afterwards does not change what their workers returned.
        reviewer.write_text(evidence)
        verifier.write_text(evidence)
        assert self.cli('fx', '--delivery', code=1).stderr == refused, refused
        # Their verdicts are taken as they returned them: a report edited afterwards does not count.
        reviewer.write_text(evidence)
        verifier.write_text(evidence)
        support.collected_attempt(self.root, 'fx', 'review/fx/2', reviewer, job='diff-review', head=head)
        support.collected_attempt(self.root, 'fx', 'e2e/fx/2', verifier, job='e2e-gate', head=head)
        review.write_text(evidence.replace('review/fx/1', 'review/fx/2').replace('e2e/fx/1', 'e2e/fx/2'))
        self.cli('fx', '--delivery')
        reviewer.write_text(evidence.replace(f'review_head: {head}', f'review_head: {start}'))
        refused = self.cli('fx', '--delivery', code=1).stderr
        assert refused == f'fx: review_by: review/fx/2 report now says review_head: {start}, not {head}\n', refused
        # Several workers may share a gate, a review split by axis or E2E by step: each must have returned it met.
        reviewer.write_text(evidence)
        split = review.with_name('review-axis.md')
        split.write_text(evidence.replace('review_status: clean', 'review_status: findings'))
        support.collected_attempt(self.root, 'fx', 'review/fx/axis', split, job='diff-review', head=head)
        review.write_text(evidence.replace('review_by: review/fx/1', 'review_by: [review/fx/2, review/fx/axis]')
                          .replace('e2e/fx/1', 'e2e/fx/2'))
        refused = self.cli('fx', '--delivery', code=1).stderr
        assert refused == 'fx: review_by: review/fx/axis returned review_status: findings, not clean\n', refused
        split.write_text(evidence)
        support.collected_attempt(self.root, 'fx', 'review/fx/axis-2', split, job='diff-review', head=head)
        review.write_text(evidence.replace('review_by: review/fx/1', 'review_by: [review/fx/2, review/fx/axis-2]')
                          .replace('e2e/fx/1', 'e2e/fx/2'))
        self.cli('fx', '--delivery')

    def test_a_review_by_written_as_a_block_list_names_each_attempt_in_it(self):
        self.write_ticket('fx/01', 'done')
        start = self.commit('start')
        self.git('switch', '-q', '-c', 'feat/fx')
        head = self.commit('reviewed work')
        self.git('switch', '-q', 'main')
        review, evidence = self.deliver('fx', 'feat/fx', start, head)
        angle = review.with_name('review-angle.md')
        angle.write_text(evidence.replace('review_status: clean', 'review_status: findings'))
        support.collected_attempt(self.root, 'fx', 'review/fx/angle', angle, job='diff-review', head=head)
        review.write_text(evidence.replace('review_by: review/fx/1', 'review_by:\n  - review/fx/1\n  - review/fx/angle'))
        refused = self.cli('fx', '--delivery', code=1).stderr
        assert refused == 'fx: review_by: review/fx/angle returned review_status: findings, not clean\n', refused
        angle.write_text(evidence)
        support.collected_attempt(self.root, 'fx', 'review/fx/angle-2', angle, job='diff-review', head=head)
        review.write_text(evidence.replace('review_by: review/fx/1', 'review_by:\n  - review/fx/1\n  - review/fx/angle-2'))
        self.cli('fx', '--delivery')

    def test_e2e_the_orchestrator_ran_itself_counts_only_where_no_reviewer_can_be_launched(self):
        self.write_ticket('fx/01', 'done')
        self.commit_gitignore()
        start = self.commit('start')
        self.git('switch', '-q', '-c', 'feat/fx')
        head = self.commit('reviewed work')
        logs = Path(tempfile.mkdtemp(prefix='zloop-checks-'))
        self.addCleanup(shutil.rmtree, logs)

        def check(name, code):
            log = logs / f'{name}.log'
            subprocess.run([sys.executable, '-B', str(support.script('run_check.py')), '--timeout', '20', '--log',
                            str(log), '--', sys.executable, '-c', f'exit({code})'], cwd=self.root,
                           capture_output=True, check=False)
            return log
        suite, lint, failing = check('suite', 0), check('checks with spaces', 0), check('failing', 4)
        self.git('switch', '-q', 'main')
        earlier = check('earlier', 0)
        review, evidence = self.deliver('fx', 'feat/fx', start, head, workers=False)
        run_by = evidence.replace('e2e_by: e2e/fx/1', f'e2e_by: [{suite}, {lint}]')
        own = [f"e2e_by: {log} is the orchestrator's own run: have an e2e-gate or diff-review worker confirm it at the "
               'head, and name that attempt' for log in (suite, lint)]
        local = run_by.replace('review_by: review/fx/1', 'review_by: local')
        review.with_name('review.json').write_text(json.dumps(dict(
            host='codex', report=str(review), route={'status': 'no_route', 'reason': 'none then'})))
        with patch.object(nt, 'ROUTED', {'codex': []}), patch.object(nt, 'ROOT', self.root), \
                patch.object(nt, 'ISSUES', self.root / '.scratch'):
            for text, refused in ((local, []),
                                  (local.replace(str(lint), str(failing)), [f'e2e_by: {failing} exited 4']),
                                  (local.replace(str(lint), str(earlier)), [f'e2e_by: {earlier} ran at {start}, not {head}']),
                                  (local.replace(str(lint), str(logs / 'missing.log')), [
                                      f'e2e_by: {logs / "missing.log"} names no collected worker attempt or check run'])):
                review.write_text(text)
                self.assertEqual(nt.structural_problems('fx'), refused)
            # A verifier that did report at this head could be launched, so its word is the one that counts.
            review.write_text(local)
            for at, refused in ((start, []), (head, own)):
                support.collected_attempt(self.root, 'fx', f'e2e/fx/{at[:4]}', review, job='e2e-gate', head=at)
                self.assertEqual(nt.structural_problems('fx'), refused)
        review.write_text(run_by)
        support.collected_attempt(self.root, 'fx', 'review/fx/1', review, job='diff-review', head=head)
        self.assertEqual(self.cli('fx', '--delivery', code=1).stderr, ''.join(f'fx: {problem}\n' for problem in own))

    def test_e2e_counts_only_from_a_worker_that_did_not_write_the_change(self):
        self.write_ticket('fx/01', 'done')
        start = self.commit('start')
        self.git('switch', '-q', '-c', 'feat/fx')
        head = self.commit('reviewed work')
        review, evidence = self.deliver('fx', 'feat/fx', start, head)
        self.cli('fx', '--delivery')
        for job, refused in (('ticket', 'fx: e2e_by: fx/ticket is a ticket attempt: name an e2e-gate or diff-review one\n'),
                             ('diff-review', '')):
            support.collected_attempt(self.root, 'fx', f'fx/{job}', review, job=job, head=head)
            review.write_text(evidence.replace('e2e/fx/1', f'fx/{job}'))
            self.assertEqual(self.cli('fx', '--delivery', code=bool(refused)).stderr, refused)
            review.write_text(evidence)
        support.collected_attempt(self.root, 'fx', 'fx/early', review, job='e2e-gate', head=start)
        review.write_text(evidence.replace('e2e/fx/1', 'fx/early'))
        self.assertEqual(self.cli('fx', '--delivery', code=1).stderr,
                         f'fx: e2e_by: fx/early was collected at {start}, not e2e_head {head}\n')

    def test_delivery_names_the_tickets_that_are_not_done(self):
        # Rule: with current review and E2E evidence, an unfinished ticket alone fails the gate, and it is named.
        self.write_ticket('fx/01', 'done')
        self.write_ticket('fx/02', 'implementing', touches='docs')
        self.write_ticket('fx/03', 'blocked', touches='tests')
        start = self.commit('start')
        self.git('switch', '-q', '-c', 'feat/fx')
        head = self.commit('reviewed work')
        self.git('switch', '-q', 'main')
        self.deliver('fx', 'feat/fx', start, head)
        refused = self.cli('fx', '--delivery', code=1).stderr
        self.assertIn('fx: tickets not done: fx/02 (implementing), fx/03 (blocked)\n',refused)

    def test_a_workstream_merged_with_its_branch_deleted_is_delivered_but_not_locally(self):
        self.merged_on_remote('fx')
        self.git('fetch', '-q', 'origin')
        self.cli('fx', '--delivery', '--completion')
        self.assertIn('not an existing branch', self.cli('fx', '--delivery', '--local-evidence', 'x', code=1).stderr)

    def test_delivery_without_a_slug_includes_workstreams_with_only_refused_files(self):
        path = self.root.resolve() / '.scratch/broken/issues/01-bad.md'
        path.parent.mkdir(parents=True)
        path.write_text('---\nticket: Not A Ticket\n---\n')
        self.assertEqual(self.cli('--delivery', code=1).stderr,
                         f"broken: it cannot be checked: {path}: invalid ticket id 'Not A Ticket'\n")

    def test_delivery_is_judged_on_its_own_workstream_whatever_another_board_file_holds(self):
        # Rule: another workstream's refused ticket file or failing ticket never fails this workstream's delivery;
        # the stop hold names --delivery as the command to run until it passes.
        self.write_ticket('fx/01', 'done')
        self.write_ticket('other/01', 'done', accepted=False)
        (self.root / '.scratch/broken/issues').mkdir(parents=True)
        (self.root / '.scratch/broken/issues/01-bad.md').write_text('---\nticket: Not A Ticket\n---\n')
        start = self.commit('start')
        self.git('switch', '-q', '-c', 'feat/fx')
        head = self.commit('reviewed work')
        self.git('switch', '-q', 'main')
        self.deliver('fx', 'feat/fx', start, head)
        self.cli('fx', '--delivery')
        refused = self.cli('broken', '--delivery', code=1).stderr
        assert refused.startswith('broken: it cannot be checked: '), refused
        assert 'status done with no acceptance' in self.cli('other', '--delivery', code=1).stderr

if __name__ == '__main__':
    unittest.main()

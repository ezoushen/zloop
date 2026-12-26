#!/usr/bin/env python3
"""A session that works on zloop's own repository is told, and stopped before dispatch or pr, while the plugin it
loaded is behind the repository's `origin/main`."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import support

URL = 'https://linear.app/team/project/x'


def lagging_repository(base, name):
    """A repository `name` under base on `main`, two commits behind its `origin/main`, that holds the plugin's hooks and
    scripts, and a detached worktree of it at the same commit; returns (repository, worktree, origin/main's commit)."""
    repo, worktree = support.plugin_repository(base, name, ahead=2)
    later = support.git(repo, 'rev-parse', 'HEAD')
    support.git(repo, 'update-ref', 'refs/remotes/origin/main', later)
    support.git(repo, 'reset', '-q', '--hard', 'HEAD~2')
    return repo, worktree, later


class PluginLag(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='zloop-lag-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.repo, self.worktree, self.later = lagging_repository(self.base, 'work')
        self.plugin = self.repo  # the plugin root: the checkout on main, behind origin/main
        self.behind = support.git(self.plugin, 'rev-parse', '--short', 'HEAD')
        self.main = support.git(self.repo, 'rev-parse', '--short', self.later)

    def set_main(self, revision, repo=None):
        repo = repo or self.repo
        support.git(repo, 'update-ref', 'refs/remotes/origin/main', support.git(repo, 'rev-parse', revision))

    def lag(self):
        """What the plugin root, two commits behind origin/main, is reported as."""
        return (f'the plugin root {self.plugin} is at {self.behind}, 2 behind origin/main at {self.main}, and this '
                f'session works in that repository. Refresh it with `git -C {self.plugin} pull --ff-only`, then start a '
                'new session (on Claude, /reload-plugins also works).')

    def session_start(self, plugin, cwd, deleted=False):
        """The lines `plugin`'s session-start hook prints as context for a session in `cwd`, which is removed under the
        session first when `deleted`."""
        command = [sys.executable, '-B', str(plugin / 'hooks' / 'session_start.py'), 'claude']
        if deleted:
            command = ['sh', '-c', 'cd "$1" && rmdir "$1" && shift && exec "$@"', 'sh', str(cwd), *command]
        result = subprocess.run(command, cwd=self.base if deleted else cwd, capture_output=True, text=True, timeout=30,
                                env=support.without_host_sessions(dict(os.environ, HERDR_ENV='0')))
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)['hookSpecificOutput']['additionalContext'].splitlines()

    def test_session_start_warns_only_when_a_dogfooded_plugin_root_lags_main(self):
        # Rule: a session on zloop's own repository learns, from local refs alone, that its plugin root lags main.
        warned = self.session_start(self.plugin, self.worktree)[1:]
        support.git(self.repo, 'update-ref', '-d', 'refs/remotes/origin/main')
        no_main = self.session_start(self.plugin, self.repo)[1:]
        self.set_main(self.behind)
        at_main = self.session_start(self.plugin, self.repo)[1:]
        other, _, _ = lagging_repository(self.base, 'other')
        elsewhere = self.base / 'elsewhere'
        elsewhere.mkdir()
        copy = self.base / 'copy'
        for folder in ('hooks', 'scripts'):
            shutil.copytree(self.repo / folder, copy / folder)
        got = {'lagging': warned, 'no origin/main': no_main, 'at origin/main': at_main,
               'plugin root in another repository': self.session_start(other, self.repo)[1:],
               'session outside any repository': self.session_start(self.plugin, elsewhere)[1:],
               'plugin root not a checkout': self.session_start(copy, self.repo)[1:]}
        self.assertEqual(got, {'lagging': [f'zloop plugin lag: {self.lag()}'], 'no origin/main': [], 'at origin/main': [],
                               'plugin root in another repository': [], 'session outside any repository': [],
                               'plugin root not a checkout': []})

    def test_an_antigravity_session_is_judged_by_the_directory_its_hook_input_names(self):
        # Rule: Antigravity runs the hook in the plugin's folder, so only the input says where the session works,
        # and it leaves out an empty field: a session without a directory still gets its host line.
        elsewhere = self.base / 'elsewhere'
        elsewhere.mkdir()
        got = []
        for payload in ({'cwd': str(self.worktree)}, {'cwd': str(elsewhere)}, {}):
            ran = subprocess.run([sys.executable, '-B', str(self.plugin / 'hooks/session_start.py'), 'antigravity'],
                                 cwd=self.plugin, input=json.dumps(payload), capture_output=True, text=True,
                                 timeout=30, env=support.without_host_sessions(dict(os.environ, HERDR_ENV='0')))
            self.assertEqual(ran.returncode, 0, ran.stderr)
            [step] = json.loads(ran.stdout)['injectSteps']
            got.append(step['systemMessage']['systemMessage'].splitlines()[1:])
        self.assertEqual(got, [[f'zloop plugin lag: {self.lag()}'], [], []])

    def test_a_lagging_plugin_root_is_judged_with_four_git_calls(self):
        # Rule: the plugin root's common directory and branch are one rev-parse and both short names one for-each-ref;
        # with the working repository's common directory and the count of commits behind, a lag costs four git calls.
        lag = support.load_script('plugin_lag.py', 'plugin_lag_calls')
        with patch.object(subprocess, 'run', wraps=subprocess.run) as run:
            self.assertEqual(lag.lagging(self.worktree, self.plugin), self.lag())
        self.assertEqual(run.call_count, 4)

    def test_a_plugin_root_off_main_or_a_deleted_cwd_is_not_judged(self):
        # Rule: the lag is judged only for a plugin root on main, where `pull --ff-only` refreshes it; a root it cannot
        # judge, or a session whose directory is gone, loses nothing of the session context.
        plugin = self.worktree  # behind origin/main, as the plugin root on main is, but detached
        got = {'detached': (self.session_start(plugin, self.repo)[1:], self.phase('dispatch', plugin)[:2])}
        support.git(plugin, 'checkout', '-q', '-b', 'feature')
        got['on a feature branch'] = (self.session_start(plugin, self.repo)[1:], self.phase('dispatch', plugin)[:2])
        context = self.session_start(self.plugin, self.repo, deleted=False)
        doomed = self.base / 'doomed'
        doomed.mkdir()
        deleted = self.session_start(self.plugin, doomed, deleted=True)
        got['deleted working directory'] = (deleted[1:], deleted[0] == context[0])
        self.assertEqual(got, {'detached': ([], (0, '')), 'on a feature branch': ([], (0, '')),
                               'deleted working directory': ([], True)})

    def phase(self, phase, plugin=None):
        """(exit status, stderr, card before, card after) of `phase` on a fresh card of the working repository, run by
        the copy of autopilot_card.py in `plugin`."""
        extra = {'publish-probe': 'ok 2026-11-27T09:00:00Z acme/widgets'}
        card = support.run_card(self.repo / '.scratch' / 'run' / 'autopilot.md', phase='refine', board=URL, **extra)
        support.research_fixture(card.parent, ['X-1'])
        before = card.read_text()
        result = subprocess.run([sys.executable, '-B', str((plugin or self.plugin) / 'scripts' / 'autopilot_card.py'),
                                 'phase', str(card), phase], env=dict(os.environ,ZLOOP_NATIVE_BOARD=json.dumps(
                                     dict(board=URL,tickets={'X-1':[]}))), capture_output=True, text=True, timeout=30)
        return result.returncode, result.stderr.strip(), before, card.read_text()

    def test_dispatch_and_pr_phases_refuse_a_lagging_dogfooded_plugin_root(self):
        # Rule: a run never enters dispatch or pr on hooks older than the repository's main; the card stays as it was.
        got, expected = {}, {}
        for phase in ('dispatch', 'pr'):
            status, error, before, after = self.phase(phase)
            got[f'{phase} lagging'] = (status, error, after == before)
            expected[f'{phase} lagging'] = (1, f'{self.lag()} Then set the phase.', True)
        self.set_main(self.behind)
        for phase in ('dispatch', 'pr'):
            status, error, before, after = self.phase(phase)
            got[f'{phase} at origin/main'] = (status, error.partition(':')[0], after)
            expected[f'{phase} at origin/main'] = ((1,'delivery verification failed',before) if phase == 'pr'
                else (0, '', before.replace('phase: refine\n', f'phase: {phase}\n')))
        self.assertEqual(got, expected)


if __name__ == '__main__':
    unittest.main()

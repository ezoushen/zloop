#!/usr/bin/env python3
"""pre-push: the full checks on each distinct pushed tip, in a temporary worktree."""
from pathlib import Path
import subprocess
import unittest

from hook_case import IDENTITY, HookRepo
from test_doc_checker import GUIDE, git


class PrePush(HookRepo):
    """Which commits are checked, where, and what stops a push."""

    def test_a_push_runs_the_suite_on_the_pushed_commit_in_a_clean_separate_tree(self):
        self.assertEqual(self.commit().returncode, 0)
        pushed = git(self.root, 'rev-parse', 'HEAD').strip()
        (self.root / 'shared/guide.md').write_text(GUIDE + '\nUncommitted [edit](nowhere.md).\n')
        (self.root / 'scratch.txt').write_text('untracked\n')
        result = self.push('main')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        [run] = self.suite_runs()
        commit, rest = run.split(' ', 1)
        directory, dirty = rest.rsplit(' ', 1)
        self.assertEqual(commit, pushed)
        self.assertNotEqual(Path(directory), self.root.resolve())
        self.assertEqual(dirty, '0', 'the suite sees only the pushed commit')
        self.assertFalse(Path(directory).parent.exists(), 'the temporary tree and its directory are removed')
        self.assertEqual(len(git(self.root, 'worktree', 'list').splitlines()), 1)
        self.assertEqual(self.remote_head(), pushed)

    def test_a_failing_suite_or_doc_error_at_the_pushed_commit_blocks_the_push(self):
        self.assertEqual(self.commit().returncode, 0)
        self.status.write_text('1')
        failed = self.push('main')
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn('pre-push', failed.stderr)
        self.assertIsNone(self.remote_head())
        self.status.write_text('0')
        (self.root / 'shared/guide.md').write_text(GUIDE + '\nSee [the old guide](old.md).\n')
        self.assertEqual(self.commit('--no-verify').returncode, 0)
        (self.root / 'shared/guide.md').write_text(GUIDE)  # fixed on disk, not committed
        blocked = self.push('main')
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn('shared/guide.md:7: error link', blocked.stdout + blocked.stderr)
        self.assertIsNone(self.remote_head())
        self.assertEqual(len(git(self.root, 'worktree', 'list').splitlines()), 1)

    def test_a_multicommit_push_checks_only_the_tip_and_a_later_push_checks_it_again(self):
        self.assertEqual(self.commit().returncode, 0)
        (self.root / 'shared/guide.md').write_text(GUIDE + '\nMore text.\n')
        self.assertEqual(self.commit().returncode, 0)
        tip = git(self.root, 'rev-parse', 'HEAD').strip()
        git(self.root, 'branch', 'same')
        for refs, count in ((('main', 'same'), 1), (('main:later',), 2)):
            result = self.push(*refs)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual([run.split()[0] for run in self.suite_runs()], [tip] * count)

    def test_every_pushed_commit_is_tested_once_and_a_deletion_runs_nothing(self):
        self.assertEqual(self.commit().returncode, 0)
        git(self.root, 'branch', 'same')
        git(self.root, 'checkout', '-q', '-b', 'topic')
        (self.root / 'shared/guide.md').write_text(GUIDE + '\nMore text.\n')
        self.assertEqual(self.commit().returncode, 0)
        git(self.root, 'checkout', '-q', 'main')
        result = self.push('main', 'same', 'topic')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        tested = sorted(run.split()[0] for run in self.suite_runs())
        expected = sorted(git(self.root, 'rev-parse', ref).strip() for ref in ('main', 'topic'))
        self.assertEqual(tested, expected)
        deleted = self.push('--delete', 'topic')
        self.assertEqual(deleted.returncode, 0, deleted.stdout + deleted.stderr)
        self.assertEqual(len(self.suite_runs()), 2)


    def test_a_failure_on_any_pushed_ref_stops_the_push(self):
        self.assertEqual(self.commit().returncode, 0)
        git(self.root, 'checkout', '-q', '-b', 'topic')
        (self.root / 'shared/guide.md').write_text(GUIDE + '\nMore text.\n')
        self.assertEqual(self.commit().returncode, 0)
        git(self.root, 'checkout', '-q', 'main')
        self.fail_at.write_text(git(self.root, 'rev-parse', 'main').strip())
        result = self.push('main', 'topic')
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(self.remote_head('main'))
        self.assertIsNone(self.remote_head('topic'))

    def test_commits_the_remote_has_are_not_retested_and_tags_count_once(self):
        self.assertEqual(self.commit().returncode, 0)
        self.assertEqual(self.push('main').returncode, 0)
        self.assertEqual(len(self.suite_runs()), 1)
        self.assertEqual(self.push('main').returncode, 0)
        git(self.root, *IDENTITY, 'tag', '-a', 'v1', '-m', 'release')
        git(self.root, 'tag', 'light')
        tags = self.push('--tags')
        self.assertEqual(tags.returncode, 0, tags.stdout + tags.stderr)
        self.assertEqual(len(self.suite_runs()), 2, 'one run for the tagged commit, none for the up-to-date main')

    def test_a_pushed_commit_without_the_checks_is_pushed_with_a_warning(self):
        self.assertEqual(self.commit().returncode, 0)
        git(self.root, 'rm', '-rq', '.agents', 'tests/run_all.py')
        old = subprocess.run(['git', '-C', str(self.root), *IDENTITY, 'commit', '-qm', 'old', '--no-verify'],
                             capture_output=True, text=True)
        self.assertEqual(old.returncode, 0, old.stderr)
        result = self.push('main')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('no doc checker', result.stderr)
        self.assertIn('no test suite', result.stderr)

    def test_a_commit_from_before_the_python_runner_runs_its_shell_suite(self):
        self.assertEqual(self.commit().returncode, 0)
        git(self.root, 'rm', '-q', 'tests/run_all.py')
        marker = self.base / 'old-suite-ran'
        suite = self.root / 'scripts/test-all.sh'
        suite.write_text(f'#!/usr/bin/env bash\ntouch "{marker}"\nexit 3\n')
        suite.chmod(0o755)
        git(self.root, 'add', '-A')
        old = subprocess.run(['git', '-C', str(self.root), *IDENTITY, 'commit', '-qm', 'old', '--no-verify'],
                             capture_output=True, text=True)
        self.assertEqual(old.returncode, 0, old.stderr)
        result = self.push('main')
        self.assertTrue(marker.exists(), result.stderr)
        self.assertNotEqual(result.returncode, 0, 'its failing suite stops the push')

    def test_a_deletion_runs_nothing_in_a_sha256_repository(self):
        repo = self.base / 'sha256'
        git(self.base, 'init', '-q', '--object-format=sha256', '-b', 'main', str(repo))
        git(repo, 'config', 'core.hooksPath', str(self.root / '.githooks'))
        (repo / 'file.txt').write_text('x\n')
        git(repo, 'add', '-A')
        git(repo, *IDENTITY, 'commit', '-qm', 'c', '--no-verify')
        remote = self.base / 'sha256.git'
        git(self.base, 'init', '-q', '--bare', '--object-format=sha256', str(remote))
        git(repo, 'push', '-q', '--no-verify', str(remote), 'main:topic')
        deleted = subprocess.run(['git', '-C', str(repo), 'push', '-q', str(remote), '--delete', 'topic'],
                                 capture_output=True, text=True)
        self.assertEqual(deleted.returncode, 0, deleted.stdout + deleted.stderr)
        self.assertNotIn('checking', deleted.stderr)


    def test_a_push_says_a_doc_reaudit_is_due_once_25_files_changed_since_the_audit_tag(self):
        # Rule: a re-audit reads what changed since the last audited head (docs/doc-audit.md), so the push names it
        # once 25 files changed; the notice never stops a push, and no audit tag means no notice.
        self.assertEqual(self.commit().returncode, 0)
        untagged = self.push('main')
        self.assertEqual(untagged.returncode, 0, untagged.stdout + untagged.stderr)
        self.assertNotIn('re-audit', untagged.stderr)
        git(self.root, *IDENTITY, 'tag', '-a', 'audit/docs-2026-01-02', '-m', 'audited')
        for index in range(22):
            (self.root / f'data/{index}.txt').parent.mkdir(exist_ok=True)
            (self.root / f'data/{index}.txt').write_text('x\n')
        self.assertEqual(self.commit().returncode, 0)
        # A move counts as its old and its new path, as audit_scope.py counts it: 22 + 2 = 24, one short.
        git(self.root, 'mv', 'scripts/run.py', 'scripts/go.py')
        self.assertEqual(self.commit().returncode, 0)
        below = self.push('main')
        self.assertEqual(below.returncode, 0, below.stdout + below.stderr)
        self.assertNotIn('re-audit', below.stderr)
        (self.root / 'data/last.txt').write_text('x\n')
        self.assertEqual(self.commit().returncode, 0)
        git(self.root, *IDENTITY, 'tag', '-a', 'v1', '-m', 'a release')  # a later tag of another kind is not an audit
        due = self.push('main')
        self.assertEqual(due.returncode, 0, due.stdout + due.stderr)
        self.assertIn('pre-push: 25 files changed since audit/docs-2026-01-02; a doc re-audit is due '
                      '(docs/doc-audit.md)', due.stderr)
        again = self.push('main')  # nothing new to push, so nothing is measured
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertNotIn('re-audit', again.stderr)

    def test_the_reaudit_notice_judges_every_pushed_ref_whatever_their_order(self):
        # Rule: a push of several refs is due when any of them is, whichever git lists first or last; a lightweight
        # audit tag counts as well.
        self.assertEqual(self.commit().returncode, 0)
        git(self.root, *IDENTITY, 'tag', 'audit/docs-2026-01-02')
        git(self.root, 'checkout', '-q', '-b', 'wide')
        for index in range(25):
            (self.root / f'data/{index}.txt').parent.mkdir(exist_ok=True)
            (self.root / f'data/{index}.txt').write_text('x\n')
        self.assertEqual(self.commit().returncode, 0)
        for turn, order in enumerate((('wide', 'main'), ('main', 'wide'))):
            with self.subTest(order=order):
                for branch in ('wide', 'main'):  # a new commit on each, so both are pushed again
                    git(self.root, 'checkout', '-q', branch)
                    (self.root / f'{branch}-{turn}.txt').write_text('x\n')
                    self.assertEqual(self.commit().returncode, 0)
                result = self.push(*order)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(f'pre-push: {26 + turn} files changed since audit/docs-2026-01-02; a doc re-audit is '
                              'due', result.stderr)

if __name__ == '__main__':
    unittest.main()

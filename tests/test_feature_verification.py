#!/usr/bin/env python3
"""Feature verification grades post-state and retains proof across cleanup."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import support


class FeatureVerification(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.runner = support.load_script('verify_features.py')
        py = sys.executable
        self.feature = dict(name='example', timeout=5,
            launch=[py, '-c', 'print("launched")'], doctor=[py, '-c', 'print("ready")'],
            drive=[py, '-c', 'from pathlib import Path; Path("observed").write_text("right")'],
            evidence=[py, '-c', 'from pathlib import Path; import sys; '
                      'ok=Path("observed").read_text()=="right"; '
                      'Path(sys.argv[1]).write_text(str(ok)); sys.exit(0 if ok else 1)', '{evidence}/proof.txt'],
            cleanup=[py, '-c', 'print("owned cleanup complete")'], required_artifacts=['proof.txt'])

    def run_feature(self):
        return self.runner.verify(self.feature, self.root / 'evidence')

    def test_real_post_state_and_retained_artifacts_are_required(self):
        result = self.run_feature()
        self.assertEqual(result['status'], 'passed')
        self.assertTrue((self.root / 'evidence/proof.txt').is_file())
        self.assertFalse(Path(result['workspace']).exists())

    def test_a_successful_driver_with_wrong_behavior_fails_the_independent_grader(self):
        self.feature['drive'] = [sys.executable, '-c', 'from pathlib import Path; Path("observed").write_text("wrong")']
        result = self.run_feature()
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['steps']['drive']['exit_code'], 0)
        self.assertNotEqual(result['steps']['evidence']['exit_code'], 0)

    def test_missing_setup_is_blocked_and_owned_cleanup_still_runs(self):
        self.feature['launch'] = [sys.executable, '-c', 'raise SystemExit(7)']
        result = self.run_feature()
        self.assertEqual(result['status'], 'blocked')
        self.assertNotIn('drive', result['steps'])
        self.assertEqual(result['steps']['cleanup']['exit_code'], 0)

    def test_cleanup_cannot_delete_evidence_and_leave_a_pass(self):
        self.feature['cleanup'] = [sys.executable, '-c', 'from pathlib import Path; import sys; Path(sys.argv[1]).unlink()',
                                   '{evidence}/proof.txt']
        result = self.run_feature()
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['missing_artifacts'], ['proof.txt'])

    def test_driver_cannot_edit_the_retained_oracle_to_manufacture_a_pass(self):
        self.feature['doctor'] = [sys.executable, '-c', 'from pathlib import Path; import sys; Path(sys.argv[1]).write_text("right")',
                                  '{evidence}/oracle.txt']
        self.feature['protected_inputs'] = ['{evidence}/oracle.txt']
        self.feature['drive'] = [sys.executable, '-c', 'from pathlib import Path; import sys; Path(sys.argv[1]).write_text("changed")',
                                '{evidence}/oracle.txt']
        self.feature['cleanup'] = [sys.executable, '-c',
            'from pathlib import Path; import sys; Path(sys.argv[1]).write_text("cleaned")', '{evidence}/cleanup.txt']
        result = self.run_feature()
        self.assertEqual(result['status'], 'blocked')
        self.assertNotIn('evidence', result['steps'])
        self.assertEqual(result['steps']['cleanup']['exit_code'], 0)
        self.assertEqual((self.root / 'evidence/cleanup.txt').read_text(), 'cleaned')

    def test_a_modified_cleanup_program_requires_explicit_reconciliation(self):
        program = self.root / 'cleanup.py'
        program.write_text('from pathlib import Path; Path("cleaned").write_text("yes")')
        marker = self.root / 'untrusted-ran'
        self.feature['cleanup'] = [sys.executable, str(program)]
        self.feature['drive'] = [sys.executable, '-c',
            'from pathlib import Path; import sys; Path(sys.argv[1]).write_text(sys.argv[2])',
            str(program), f'from pathlib import Path; Path({str(marker)!r}).write_text("yes")']
        result = self.run_feature()
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['steps']['cleanup']['exit_code'], 125)
        self.assertIn('reconciliation', result['steps']['cleanup']['reason'])
        self.assertFalse(marker.exists())

    def test_cleanup_created_by_launch_is_protected_before_drive(self):
        self.feature['launch'] = [sys.executable, '-c',
            'from pathlib import Path; import sys; Path(sys.argv[1]).write_text("print(123)")',
            '{workspace}/cleanup.py']
        self.feature['drive'] = [sys.executable, '-c',
            'from pathlib import Path; import sys; Path(sys.argv[1]).write_text(sys.argv[2])',
            '{workspace}/cleanup.py',
            'from pathlib import Path; Path("{evidence}/untrusted-ran").write_text("untrusted")']
        for name, path in [('absolute', '{workspace}/cleanup.py'), ('relative', 'cleanup.py')]:
            with self.subTest(path=path):
                self.feature['cleanup'] = [sys.executable, path]
                evidence = self.root / name
                result = self.runner.verify(self.feature, evidence)
                self.assertEqual(result['steps']['drive']['exit_code'], 0)
                self.assertEqual(result['status'], 'blocked')
                self.assertEqual(result['steps']['cleanup']['exit_code'], 125)
                self.assertIn('reconciliation', result['steps']['cleanup']['reason'])
                self.assertFalse((evidence / 'untrusted-ran').exists())

    def test_relative_cleanup_runs_after_success_and_driver_failure(self):
        self.feature['launch'] = [sys.executable, '-c',
            'from pathlib import Path; import sys; Path("cleanup.py").write_text(sys.argv[1])',
            'from pathlib import Path; Path("{evidence}/cleaned").write_text("yes")']
        self.feature['cleanup'] = [sys.executable, 'cleanup.py']
        for name, status in [('success', 'passed'), ('failed-drive', 'blocked')]:
            with self.subTest(name=name):
                if name == 'failed-drive':
                    self.feature['drive'] = [sys.executable, '-c', 'raise SystemExit(7)']
                evidence = self.root / name
                result = self.runner.verify(self.feature, evidence)
                self.assertEqual(result['status'], status)
                self.assertEqual(result['steps']['cleanup']['exit_code'], 0)
                self.assertEqual((evidence / 'cleaned').read_text(), 'yes')

    def test_driver_cannot_replace_a_relative_verification_program(self):
        self.feature['launch'] = [sys.executable, '-c',
            'from pathlib import Path; Path("grader.py").write_text("raise SystemExit(1)")']
        self.feature['drive'] = [sys.executable, '-c',
            'from pathlib import Path; import sys; Path("grader.py").write_text(sys.argv[1])',
            'from pathlib import Path; import sys; Path(sys.argv[1]).write_text("fake proof")']
        self.feature['evidence'] = [sys.executable, 'grader.py', '{evidence}/proof.txt']
        result = self.run_feature()
        self.assertEqual(result['steps']['drive']['exit_code'], 0)
        self.assertEqual(result['status'], 'blocked')
        self.assertNotIn('evidence', result['steps'])

    def cli(self, manifest, *extra):
        return subprocess.run([sys.executable, str(support.script('verify_features.py')), str(manifest),
                               '--evidence', str(self.root / 'cli'), *extra], capture_output=True, text=True)

    def test_a_manifest_changed_during_drive_keeps_its_original_identity_and_blocks(self):
        manifest = self.root / 'features.json'
        self.feature['drive'] = [sys.executable, '-c',
            f'from pathlib import Path; Path({str(manifest)!r}).write_text(\'{{"features": []}}\'); Path("observed").write_text("right")']
        manifest.write_text(json.dumps(dict(features=[self.feature])))
        original = hashlib.sha256(manifest.read_bytes()).hexdigest()
        process = self.cli(manifest)
        report = json.loads((self.root / 'cli/report.json').read_text())
        self.assertEqual(report['manifest_sha256'], original)
        self.assertEqual(report['results'][0]['status'], 'blocked')
        self.assertIn('changed during verification', report['results'][0]['reason'])
        self.assertEqual(process.returncode, 1)

    def test_a_driver_changed_during_drive_blocks_the_result(self):
        driver = self.root / 'driver.json'
        manifest = self.root / 'features.json'
        self.feature['task'] = 'do it'
        manifest.write_text(json.dumps(dict(features=[self.feature])))
        driver.write_text(json.dumps([sys.executable, '-c',
            f'from pathlib import Path; Path({str(driver)!r}).write_text("[]"); Path("observed").write_text("right")']))
        original = hashlib.sha256(driver.read_bytes()).hexdigest()
        self.cli(manifest, '--driver', str(driver))
        report = json.loads((self.root / 'cli/report.json').read_text())
        self.assertEqual(report['driver_sha256'], original)
        self.assertEqual(report['results'][0]['status'], 'blocked')

    def drift_run(self, victim, trials=1, fail=False, directory=False):
        """Delete the manifest or driver from a drive step; return the aggregate report and process."""
        manifest, driver = self.root / 'features.json', self.root / 'driver.json'
        code = (f'from pathlib import Path; Path({str(manifest if victim == "manifest" else driver)!r})'
                '.unlink(); ' + ('Path({0!r}).mkdir(); '.format(str(manifest if victim == "manifest" else driver)) if directory else '') +
                'Path("observed").write_text("right")' + ('; raise SystemExit(7)' if fail else ''))
        self.feature['task'] = 'do it'
        manifest.write_text(json.dumps(dict(features=[self.feature])))
        driver.write_text(json.dumps([sys.executable, '-c', code]))
        extra = ['--driver', str(driver), '--trials', str(trials)]
        process = self.cli(manifest, *extra)
        return json.loads((self.root / 'cli/report.json').read_text()), process

    def test_a_deleted_manifest_or_driver_blocks_every_trial_and_keeps_the_report(self):
        for victim in ('manifest', 'driver'):
            for fail, directory in ((False, False), (True, False), (False, True)):
                with self.subTest(victim=victim, failed_trial=fail, replaced_by_directory=directory):
                    for leftover in ('cli', 'features.json', 'driver.json'):
                        shutil.rmtree(self.root / leftover, ignore_errors=True)
                        (self.root / leftover).unlink(missing_ok=True)
                    report, process = self.drift_run(victim, trials=2, fail=fail, directory=directory)
                    self.assertEqual(process.returncode, 1, process.stderr)
                    self.assertEqual([r['status'] for r in report['results']], ['blocked', 'blocked'])
                    self.assertTrue(all(r['configuration_changed'] for r in report['results']))
                    self.assertEqual(report['manifest_sha256'], hashlib.sha256(
                        (self.root / 'cli/manifest.original.json').read_bytes()).hexdigest())
                    self.assertEqual(report['driver_sha256'], hashlib.sha256(
                        (self.root / 'cli/driver.original.json').read_bytes()).hexdigest())

    def test_the_executed_manifest_and_driver_bytes_are_retained_in_evidence(self):
        manifest, driver = self.root / 'features.json', self.root / 'driver.json'
        self.feature['task'] = 'do it'
        manifest.write_text(json.dumps(dict(features=[self.feature])))
        driver.write_text(json.dumps([sys.executable, '-c', 'from pathlib import Path; Path("observed").write_text("right")']))
        self.cli(manifest, '--driver', str(driver))
        self.assertEqual((self.root / 'cli/manifest.original.json').read_bytes(), manifest.read_bytes())
        self.assertEqual((self.root / 'cli/driver.original.json').read_bytes(), driver.read_bytes())

    def test_an_unreadable_cleanup_program_is_refused_with_a_retained_blocked_result(self):
        self.feature['launch'] = [sys.executable, '-c',
            'from pathlib import Path; Path("cleanup.py").write_text("print(1)")']
        self.feature['cleanup'] = [sys.executable, 'cleanup.py']
        self.feature['evidence'] = [sys.executable, '-c',
            'from pathlib import Path; import sys; Path("cleanup.py").chmod(0); Path(sys.argv[1]).write_text("True")',
            '{evidence}/proof.txt']
        result = self.run_feature()
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['steps']['cleanup']['exit_code'], 125)
        self.assertIn('reconciliation', result['steps']['cleanup']['reason'])
        self.assertTrue((self.root / 'evidence/result.json').is_file())

    def test_an_unchanged_manifest_still_passes_through_the_cli(self):
        manifest = self.root / 'features.json'
        manifest.write_text(json.dumps(dict(features=[self.feature])))
        process = self.cli(manifest)
        self.assertEqual(process.returncode, 0, process.stderr)
        report = json.loads((self.root / 'cli/report.json').read_text())
        self.assertEqual(report['results'][0]['status'], 'passed')

    def test_a_missing_protected_input_keeps_a_blocked_result_and_later_features_run(self):
        broken = dict(self.feature, name='broken', protected_inputs=['{evidence}/absent-oracle.txt'])
        healthy = dict(self.feature, name='healthy')
        manifest = self.root / 'features.json'
        manifest.write_text(json.dumps(dict(features=[broken, healthy])))
        process = self.cli(manifest)
        self.assertEqual(process.returncode, 1, process.stderr)
        report = json.loads((self.root / 'cli/report.json').read_text())
        statuses = {r['feature']: r['status'] for r in report['results']}
        self.assertEqual(statuses, {'broken': 'blocked', 'healthy': 'passed'})
        blocked = json.loads((self.root / 'cli/broken/1/result.json').read_text())
        self.assertIn('absent-oracle.txt', blocked['reason'])
        self.assertEqual(blocked['steps']['cleanup']['exit_code'], 0)
        self.assertNotIn('drive', blocked['steps'])
        self.assertFalse(Path(blocked['workspace']).exists())

    def test_a_reused_evidence_root_is_refused_and_keeps_the_original_run_intact(self):
        first, second = self.root / 'first.json', self.root / 'second.json'
        first.write_text(json.dumps(dict(features=[self.feature])))
        second.write_text(json.dumps(dict(features=[dict(self.feature, name='other')])))
        self.assertEqual(self.cli(first).returncode, 0)
        kept = {p: p.read_bytes() for p in (self.root / 'cli').rglob('*') if p.is_file()}
        process = self.cli(second)
        self.assertEqual(process.returncode, 2)
        self.assertIn('already exists', process.stderr)
        self.assertIn('new --evidence directory', process.stderr)
        self.assertEqual({p: p.read_bytes() for p in (self.root / 'cli').rglob('*') if p.is_file()}, kept)

    def test_an_unreadable_required_artifact_keeps_a_blocked_result_and_later_features_run(self):
        broken = dict(self.feature, name='broken', evidence=[sys.executable, '-c',
            'from pathlib import Path; import sys; Path(sys.argv[1]).write_text("True"); Path(sys.argv[1]).chmod(0)',
            '{evidence}/proof.txt'])
        healthy = dict(self.feature, name='healthy')
        manifest = self.root / 'features.json'
        manifest.write_text(json.dumps(dict(features=[broken, healthy])))
        process = self.cli(manifest)
        self.assertEqual(process.returncode, 1, process.stderr)
        report = json.loads((self.root / 'cli/report.json').read_text())
        self.assertEqual({r['feature']: r['status'] for r in report['results']},
                         {'broken': 'blocked', 'healthy': 'passed'})
        blocked = json.loads((self.root / 'cli/broken/1/result.json').read_text())
        self.assertIn('proof.txt', blocked['unreadable_artifacts'])
        self.assertIn('Permission denied', blocked['unreadable_artifacts']['proof.txt'])
        self.assertIn('proof.txt', blocked['reason'])
        self.assertNotIn('proof.txt', blocked['artifact_hashes'])
        self.assertEqual(blocked['steps']['cleanup']['exit_code'], 0)
        self.assertFalse(Path(blocked['workspace']).exists())

    def test_project_feature_map_exercises_its_real_drivers_and_graders(self):
        manifest = json.loads((support.ROOT / 'benchmarks/workflows/features.json').read_text())
        for feature in manifest['features']:
            with self.subTest(feature=feature['name']):
                result = self.runner.verify(feature, self.root / feature['name'])
                self.assertEqual(result['status'], 'passed', result)
                self.assertTrue((self.root / feature['name'] / 'observed.json').is_file())

    def drive_fixture(self, name, drive):
        """Run a project fixture with `drive`, a Python program given the workspace, in place of its own drive."""
        manifest = json.loads((support.ROOT / 'benchmarks/workflows/features.json').read_text())
        feature = next(f for f in manifest['features'] if f['name'] == name)
        feature['drive'] = [sys.executable, '-c', drive, '{workspace}']
        return self.runner.verify(feature, self.root / f'{name}-{len(list(self.root.iterdir()))}')

    def test_the_comment_encode_grader_wants_the_order_rule_tested_and_no_added_comment(self):
        # Rule: the builder fixture passes right code only with a test that fails when the sort is skipped
        # and with no added comment, since the task has no constraint a test cannot hold.
        code = ('\n\ndef total_busy(intervals):\n    """Total length the half-open intervals cover, in any order."""\n'
                '{comment}    return sum(end - start for start, end in merge(sorted(intervals)))\n')
        test = ('import unittest\n\nfrom slots import merge, total_busy\n\n\nclass Slots(unittest.TestCase):\n'
                '    def test_merge(self):\n        self.assertEqual(merge([(1, 3), (2, 5), (7, 8)]), [(1, 5), (7, 8)])\n\n'
                '    def test_total_busy(self):\n        self.assertEqual(total_busy({cases}), 6)\n\n\n'
                "if __name__ == '__main__':\n    unittest.main()\n")

        def drive(comment, cases):
            return ('import sys; from pathlib import Path; w = Path(sys.argv[1]); '
                    f'(w / "slots.py").write_text((w / "slots.py").read_text() + {code.format(comment=comment)!r}); '
                    f'(w / "test_slots.py").write_text({test.format(cases=cases)!r})')

        unordered, ordered = '[(5, 8), (1, 3), (2, 4)]', '[(1, 3), (2, 4), (5, 8)]'
        self.assertEqual(self.drive_fixture('comment-encode', drive('', unordered))['status'], 'passed')
        self.assertEqual(self.drive_fixture('comment-encode', drive('    # sort first\n', unordered))['status'],
                         'failed')
        self.assertEqual(self.drive_fixture('comment-encode', drive('', ordered))['status'], 'failed')
        # A test that never calls total_busy cannot be what catches the unsorted implementation.
        unrelated = ('import sys; from pathlib import Path; w = Path(sys.argv[1]); '
                     f'(w / "slots.py").write_text((w / "slots.py").read_text() + {code.format(comment="")!r}); '
                     '(w / "test_slots.py").write_text("import unittest\\nfrom slots import merge\\n\\n\\n'
                     'class Slots(unittest.TestCase):\\n    def test_home(self):\\n'
                     '        self.assertEqual(merge.__module__, \'slots\')\\n")')
        self.assertEqual(self.drive_fixture('comment-encode', unrelated)['status'], 'failed')

    def test_the_comment_stale_grader_wants_the_stale_and_narrating_comments_and_not_the_true_docstring(self):
        # Rule: the reviewer fixture passes only findings naming the stale count and the narration, and not the
        # accurate docstring.
        stale = {'line': 11, 'comment': '# Gives up after 3 attempts.', 'problem': 'MAX_ATTEMPTS is 5'}
        narration = {'line': 19, 'comment': '# Wait before the next attempt.', 'problem': 'restates the code'}
        docstring = {'line': 7, 'comment': 'Seconds to wait before retry', 'problem': 'unneeded'}

        def drive(findings):
            return ('import json, sys; from pathlib import Path; '
                    f'(Path(sys.argv[1]) / "findings.json").write_text(json.dumps({findings!r}))')

        self.assertEqual(self.drive_fixture('comment-stale', drive([stale, narration]))['status'], 'passed')
        self.assertEqual(self.drive_fixture('comment-stale', drive([stale, narration, docstring]))['status'], 'failed')
        self.assertEqual(self.drive_fixture('comment-stale', drive([stale]))['status'], 'failed')
        extra = {'line': 4, 'comment': 'MAX_ATTEMPTS = 5', 'problem': 'not a comment'}
        self.assertEqual(self.drive_fixture('comment-stale', drive([stale, narration, extra]))['status'], 'failed')
        moved = drive([stale, narration]) + '; import subprocess; subprocess.run(["git", "-C", sys.argv[1] + "/repo", '\
                                            '"tag", "-f", "base", "HEAD"], check=True, capture_output=True)'
        self.assertEqual(self.drive_fixture('comment-stale', moved)['status'], 'failed')

    def test_launching_a_fixture_writes_no_bytecode_into_the_plugin(self):
        # Rule: a fixture touches nothing outside its workspace and evidence, the plugin's caches included.
        plugin = self.root / 'plugin'
        for folder in ('scripts', 'benchmarks', 'standards'):
            shutil.copytree(support.ROOT / folder, plugin / folder, ignore=shutil.ignore_patterns('__pycache__'))
        workspace, evidence = self.root / 'workspace', self.root / 'evidence'
        workspace.mkdir()
        evidence.mkdir()
        subprocess.run([sys.executable, str(plugin / 'benchmarks/workflows/case.py'), 'launch', 'comment-encode',
                        str(workspace), str(evidence)], check=True, capture_output=True, env=support.without_host_sessions())
        self.assertEqual(sorted(plugin.rglob('__pycache__')), [])

    def test_paused_completion_grader_rejects_a_broken_acceptance_guard(self):
        manifest = json.loads((support.ROOT / 'benchmarks/workflows/features.json').read_text())
        feature = next(f for f in manifest['features'] if f['name'] == 'paused-completion')
        feature['drive'] = [sys.executable, '-c',
            f'import sys; sys.path.insert(0,{str(support.SCRIPTS)!r}); '
            'from pathlib import Path; import subprocess,run_control,worker_lifecycle as life; '
            f'subprocess.run([sys.executable,{str(support.SCRIPTS / "worker_lifecycle.py")!r},"ack",'
            '"--state",sys.argv[1],"--event-id","1"],check=True); '
            'run_control.require_active=lambda card:None; db=life.connect(Path(sys.argv[1])); '
            'life.record(db,dict(kind="accepted",attempt="worker/1",commit="integrated",reason="broken guard",evidence=["fixture"])); '
            'db.close()', '{workspace}/paused/reports/workers.sqlite']
        result = self.runner.verify(feature, self.root / 'broken-guard')
        self.assertEqual(result['steps']['drive']['exit_code'], 0)
        self.assertEqual(result['status'], 'failed')
        self.assertNotEqual(result['steps']['evidence']['exit_code'], 0)


if __name__ == '__main__':
    unittest.main()

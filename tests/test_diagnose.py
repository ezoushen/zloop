#!/usr/bin/env python3
"""Diagnosis builds a failing loop before any theory; the user types it or the agent loads it on a defect."""
import re
import unittest

import support
from support import prose

ROOT = support.ROOT
DOC = 'skills/diagnose/SKILL.md'


class Diagnose(unittest.TestCase):
    def test_the_diagnose_doc_states_each_rule(self):
        text = prose(DOC).lower()
        for rule in ('build one fast, repeatable command that fails on this bug, before any theory',
                     'shrink it to the smallest case that still fails',
                     'rank 3–5 falsifiable hypotheses before testing any',
                     'the failing case is kept as the regression test',
                     'redact every secret before showing a command, its output or a captured artifact',
                     "ask the user before touching their devices",
                     'diagnose only, never repair',
                     'one reproducer per finding'):
            with self.subTest(rule=rule):
                self.assertIn(rule, text)

    def test_the_diagnose_doc_names_no_language_specific_tooling(self):
        source = (ROOT / DOC).read_text()
        self.assertNotIn('```', source)
        # The only code spans are the redaction marker, the bootstrap path every command first reads and the tdd skill.
        self.assertEqual(set(re.findall(r'`([^`]+)`', source)), {'<REDACTED>', '../../bootstrap.md', '/zloop:tdd'})
        text = prose(DOC).lower()
        for tool in ('pytest', 'unittest', 'python', 'jest', 'node', 'npm', 'yarn', 'playwright', 'puppeteer', 'curl',
                     'cargo', 'go test', 'gradle', 'maven', 'dotnet', 'rspec', 'xcodebuild', 'swift test',
                     'git bisect', 'performance.now'):
            with self.subTest(tool=tool):
                self.assertNotIn(tool, text)

    def test_the_reproduce_job_and_the_blocked_ticket_step_use_it(self):
        for path, link in (('skills/review/jobs/reproduce.md', '../../diagnose/SKILL.md'),
                           ('skills/dispatch/iteration.md', '../diagnose/SKILL.md')):
            with self.subTest(path=path):
                self.assertIn(f']({link})', prose(path))
        self.assertIn('diagnose defects under [diagnosis](../diagnose/SKILL.md)',
                      prose('skills/dispatch/iteration.md'))

    def test_invoked_directly_the_fix_follows_the_diagnosis_test_first(self):
        # Diagnosis itself still never repairs; a user who asked for the fix gets it only after the cause is
        # confirmed, starting from the reproducer as a failing test.
        section = prose(DOC).split('## Invoked directly', 1)[1]
        for rule in ('only after the confirmed cause',
                     'the shrunk case becomes the failing test at the seam where the defect occurs',
                     '](../../standards/tdd.md)',
                     'with the user in place of the ticket, as `/zloop:tdd` works it',
                     'confirm the seam with the user before the test'):
            with self.subTest(rule=rule):
                self.assertIn(rule, section)
        self.assertIn('runtime bootstrap', prose(DOC))
        self.assertFalse((ROOT / 'runtime/diagnose').exists())

    def test_a_report_of_several_claims_is_listed_from_the_report_alone_before_the_loop(self):
        # Each kind of claim names the stage that settles it, so no claim is taken on the reporter's word.
        text = prose(DOC).lower()
        self.assertIn('## take in a report', text)
        self.assertLess(text.index('## take in a report'), text.index('## build the loop'))
        section = text.split('## take in a report', 1)[1].split('## build the loop', 1)[0]
        for rule in ('makes more than one claim, list the claims before building the loop',
                     'work from the report alone',
                     'give each claim an id and sort it by what settles it',
                     '**symptom:** what was observed. the failing command settles it',
                     'shrinking settles it: remove or swap it and rerun',
                     'it enters the ranking as one hypothesis, with no head start',
                     'the source that owns it settles it, cited by path and line, command and output, or link and '
                     'version'):
            with self.subTest(rule=rule):
                self.assertIn(rule, section)

    def test_the_contract_limits_the_loop_to_unexplained_reported_symptoms(self):
        section = prose(DOC).lower().split('## take in a report', 1)[1].split('## build the loop', 1)[0]
        for rule in ('settle the expected behavior first, from the requirement, specification or document that owns it '
                     'rather than the code under suspicion',
                     'for each reported symptom the contract explains, record the citation and skip the defect loop',
                     'if it explains them all, stop and return the claim verdicts',
                     'confirm an observation only with output from the exact reported call or an existing execution trace',
                     'without either, mark the observation unverified even when the contract predicts it',
                     'build the loop only for the remaining reported symptoms'):
            with self.subTest(rule=rule):
                self.assertIn(rule, section)

    def test_each_claim_returns_with_a_verdict_and_an_unreproduced_symptom_stays_unverified(self):
        # Failing to reproduce shows only that this attempt did not reach the failure, so it never disproves the report.
        section = prose(DOC).split('## Return', 1)[1].split('## Invoked directly', 1)[0]
        for rule in ("add every claim's ID and verdict with its deciding evidence",
                     'CONFIRMED, FALSE-POSITIVE with the disproof, or UNVERIFIED with what was tried and what is '
                     'missing',
                     'A reproduced observation is CONFIRMED even when the behavior is intended',
                     'A symptom that could not be reproduced is UNVERIFIED, never disproved'):
            with self.subTest(rule=rule):
                self.assertIn(rule, section)

    def test_the_intake_is_for_a_report_and_a_caller_with_findings_skips_it(self):
        # Review's reproduce job hands over findings that already carry IDs; splitting them again would renumber them.
        text = prose(DOC)
        section = text.split('## Take in a report', 1)[1].split('## Build the loop', 1)[0]
        self.assertIn('A caller that assigns findings has already listed the claims; keep its IDs and skip this step',
                      section)
        direct = text.split('## Invoked directly', 1)[1]
        self.assertIn('return from intake when the contract explains every reported symptom', direct)

    def test_the_agent_loads_it_on_what_the_user_reports(self):
        # Its direct path offers a fix only the user asked for, so it fires on the user's report, not on the agent's
        # own failing check mid-task.
        description = re.search(r'^description: (.+)$', (ROOT / DOC).read_text(), re.M).group(1)
        self.assertIn('Use when the user reports', description)


if __name__ == '__main__':
    unittest.main()

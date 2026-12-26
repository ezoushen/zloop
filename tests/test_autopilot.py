#!/usr/bin/env python3
"""autopilot asks its questions once, confirms a run card, then runs the rest of the loop alone until one stated
terminal state; it never decides an action on the pause list and merges only through the repository's normal path."""
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import support
from support import prose

ROOT = support.ROOT
card = support.load_script('autopilot_card.py', 'autopilot_card')
pr_safety = support.load_script('pr_safety.py', 'pr_safety')
review_target = support.load_script('review_target.py', 'review_target')
SKILL = ROOT / 'skills/autopilot/SKILL.md'
CARD = ROOT / 'skills/autopilot/run-card.md'
RESERVED = ROOT / 'runtime/ask/reserved.md'
# The terminal states autopilot names, and its pause list: the grant-only kind of the reserved decisions, which
# runtime/ask/reserved.md owns for every hands-off run (PAUSES); autopilot's own text keeps the two that are its own
# (OWN_PAUSES).
STATES = ('`delivered`', '`delivered-local`', '`merged`', '`waiting-on-user`', '`paused-allowance`', '`paused-by-user`',
          '`blocked`')
PAUSES = ('login or permission prompt', 'credentials', 'spending money', 'deleting data', 'production change',
          'a merge', 'missing approval', 'weakens an acceptance criterion or its Verify',
          'narrows a decision the user made', 'any action the mandate or run card leaves ungranted')
OWN_PAUSES = ('merging without `--auto-merge`', 'missing approval')


def grant_only():
    """The grant-only kind of the reserved decisions, as its owner states it."""
    return prose(RESERVED).split('**Grant-only:**', 1)[1].split('Research can replace', 1)[0]


class RunCard(unittest.TestCase):
    def test_the_card_holds_every_field_the_stop_condition_needs(self):
        text = CARD.read_text()
        for field in ('## Goal', '## Acceptance criteria', '## Stop condition', '## Granted actions',
                      '## Pause list', '## Assumptions', '## State'):
            self.assertIn(field, text)
        state = text.split('## State', 1)[1]
        for key in ('confirmed:', 'session:', 'auto-merge:', 'phase:', 'terminal:', 'resume:'):
            self.assertIn(key, state)
        self.assertIn('.scratch/<slug>/autopilot.md', prose(SKILL))

    def test_the_card_is_workflow_state_that_a_rule_about_project_files_does_not_forbid(self):
        # Rule: the card is workflow state, so a goal's principle about project files never keeps it out of `.scratch/`.
        self.assertIn('a principle about the project\'s files never keeps them out of `.scratch/`', prose(SKILL))

    def test_the_goal_form_runs_aligns_interview_before_the_card(self):
        start = ' '.join(SKILL.read_text().split('## Start', 1)[1].split('\n## ', 1)[0].split())
        self.assertIn('run [align](../align/SKILL.md) with its interview', start)

    def test_the_start_settles_verify_lines_that_tell_success_from_failure_before_the_card(self):
        # Rule: align's interview settles acceptance criteria whose Verify lines tell success from failure.
        start = prose(SKILL).split('## Start', 1)[1].split('## Run', 1)[0]
        self.assertIn('acceptance criteria with Verify lines that tell success from failure', start)

    def test_an_existing_card_continues_from_its_state_on_a_take_over(self):
        # Rule: a take-over of an existing card continues from the State it recorded.
        start = prose(SKILL).split('## Start', 1)[1].split('## Run', 1)[0]
        self.assertIn('With an existing card, continue from its State.', start)

    def test_the_user_confirms_the_card_once_and_is_asked_nothing_after(self):
        text = prose(SKILL)
        self.assertIn('asks the user to confirm it once', text)
        self.assertIn('After confirmation, ask the user nothing', text)
        self.assertIn('Record the confirmation on the card', text)
        # A terminal state such as `waiting-on-user` hides an unconfirmed card from the bootstrap trigger.
        self.assertIn('Keep `terminal:` empty while waiting for it', text)

    def test_the_card_is_re_read_after_compaction(self):
        bootstrap = prose(ROOT / 'bootstrap.md')
        self.assertIn('An autopilot run card with no terminal state', bootstrap)
        self.assertIn('that this conversation created or took over', bootstrap)
        self.assertIn('unconfirmed card starts no phase', bootstrap)
        self.assertIn('](skills/autopilot/SKILL.md)', bootstrap)


class ComposedPhases(unittest.TestCase):
    def test_the_confirmed_card_stands_for_the_checks_the_phases_ask_of_the_user(self):
        text = prose(SKILL)
        self.assertIn("stands for the user's check of newly cut and split tickets", text)
        self.assertIn('Candidate ADRs the user has not approved are not written', text)
        self.assertIn('approved ones are written as dispatch says', text)

    def test_each_phase_runs_with_the_grants_the_loop_needs(self):
        run = SKILL.read_text().split('## Run', 1)[1].split('\n## ', 1)[0]
        self.assertRegex(run, r'1\. \[refine\]\(\.\./refine/SKILL\.md\) the brief into tickets')
        self.assertRegex(run, r'\[dispatch\]\(\.\./dispatch/SKILL\.md\)[^\n]*`--autofix`')
        self.assertRegex(' '.join(run.split()), r'\[pr\]\(\.\./pr/SKILL\.md\).*push the workstream branch and open the PR')

    def test_local_delivery_requires_permission_when_there_is_no_pr_host(self):
        stop = prose(SKILL).split('## Stop', 1)[1]
        local = stop.split('- `delivered-local`:', 1)[1].split(' - ', 1)[0]
        self.assertIn('no PR host', local)
        self.assertIn('the card permits local delivery', local)
        waiting = stop.split('- `waiting-on-user`:', 1)[1].split(' - ', 1)[0]
        self.assertIn('a PR-only card has no authorized publication path', waiting)
        publication = prose(ROOT / 'skills/pr/SKILL.md').split('### Delivery without a PR', 1)[1]
        self.assertIn('confirm delivery evidence as in step 1 and retain the local delivery report', publication)
        self.assertIn('Skip push, PR creation and the check watch', publication)

    def test_the_card_links_to_the_canonical_pause_list(self):
        self.assertIn('[pause list](SKILL.md#decide-without-asking)', prose(CARD))
        pauses = prose(SKILL).split('## Decide without asking', 1)[1].split('## While paused', 1)[0]
        self.assertIn('each grant-only [reserved decision](../../runtime/ask/reserved.md)', pauses)
        for pause in OWN_PAUSES:
            self.assertIn(pause, pauses)
        for pause in PAUSES:
            self.assertIn(pause, grant_only())

    def test_a_workstream_run_directly_on_main_ends_at_local_delivery(self):
        local = next(line for line in SKILL.read_text().split('## Stop', 1)[1].split('\n- ') if line.startswith('`delivered-local`'))
        self.assertIn('ran directly on `main`', ' '.join(local.split()))

    def test_choices_reserved_to_the_user_by_the_phases_are_never_decided(self):
        text = prose(SKILL)
        self.assertIn('The pause list is never decided', text)
        # A change to what was agreed, even a possible one, a weaker Verify and a narrowed decision are the user's
        # ruling. Only weakening and narrowing: a split ticket's new Verify lines are not reserved.
        for reserved in ('it changes, or may change, what was agreed', 'weakens an acceptance criterion or its Verify',
                         'narrows a decision the user made'):
            self.assertIn(reserved, grant_only())


class StopCondition(unittest.TestCase):
    def test_each_run_ends_in_exactly_one_named_state_with_evidence(self):
        stop = SKILL.read_text().split('## Stop', 1)[1]
        listed = re.findall(r'^- (`[a-z-]+`):', stop, re.M)
        self.assertEqual(sorted(listed), sorted(STATES))
        self.assertIn('exactly one terminal state, with its evidence', prose(SKILL))

    def test_missing_proof_never_holds_back_the_pr_and_waits_for_the_user_only_where_the_user_must_settle_it(self):
        text = prose(SKILL)
        self.assertIn('Missing proof is listed in the PR, never a question or a reason to hold it back', text)
        self.assertIn('A criterion only the user can settle, or no reviewer can judge, ends the run `waiting-on-user` with the PR open', text)

    def test_a_pause_list_action_ends_the_run_waiting_on_the_user_instead_of_being_decided(self):
        text = prose(SKILL)
        for pause in OWN_PAUSES:
            self.assertIn(pause, text)
        pauses = text.split('## Decide without asking', 1)[1].split('## While paused', 1)[0]
        self.assertIn('End `waiting-on-user`', pauses)
        # The owner says the same of any hands-off run: a grant-only decision is waited on, never taken.
        self.assertIn("wait for the user's grant or ruling", prose(RESERVED))

    def test_low_allowance_pauses_after_the_step_in_progress(self):
        text = prose(SKILL)
        self.assertIn('scripts/allowance.py" status', text)
        self.assertIn('`critical`', text)
        self.assertIn('Pause only when the resolver refuses a needed job for want of an eligible candidate', text)
        self.assertIn('ask the user whether to include the critical provider', text)
        self.assertIn('finish the step in progress, commit passing work and end `paused-allowance`', text)


class Flags(unittest.TestCase):
    def test_auto_merge_merges_only_through_the_normal_path(self):
        merged = next(line for line in SKILL.read_text().splitlines() if line.startswith('- `merged`'))
        self.assertIn('[approval path](../../runtime/board/approval-path.md)', merged)
        approval = prose(ROOT / 'runtime/board/approval-path.md')
        auto_merge = approval.split('## Automated merge', 1)[1]
        self.assertIn('an explicit user grant', auto_merge)
        self.assertIn('through the normal GitHub path', auto_merge)
        self.assertIn('without an admin override', auto_merge)
        self.assertIn('An author cannot satisfy their own independent-review requirement', approval)

    def test_the_typed_auto_merge_flag_is_the_grant_and_a_take_over_reads_the_typed_command(self):
        auto_merge = prose(ROOT / 'runtime/board/approval-path.md').split('## Automated merge', 1)[1]
        self.assertIn('the `--auto-merge` the user typed with the autopilot command is that grant', auto_merge)
        self.assertIn("GitHub's own `clean` merge state", auto_merge)
        control = prose(ROOT / 'runtime/workers/control.md').split('## Take over a managed run', 1)[1]
        self.assertIn('scripts/run_control.py resume <card>', control)
        self.assertIn('--runtime <host> --native <absolute-native-record> --expect <revision>', control)
        self.assertIn('the latest autopilot command the user typed in a session the card binds', control)
        self.assertIn('A command changes one run once', control)
        self.assertIn('the command that started it carries the flag', control)
        self.assertIn('a person started the current turn of the bound T3 conversation', control)
        self.assertIn('the message an agent launched a T3 thread with does not count there', control)
        self.assertIn('makes one merge call to GitHub with the reviewed SHA', control)

    def test_take_over_reuses_the_session_and_asks_only_what_is_unsettled(self):
        text = prose(SKILL)
        self.assertIn('`autopilot --take-over`', text)
        self.assertIn('reuses accepted decisions, tickets and reports', text)
        self.assertIn('asks only the align questions still unsettled', text)
        self.assertIn('A confirmed card whose goal, criteria and grants are unchanged is not reconfirmed', text)
        self.assertIn('Once the pending cause is resolved and take-over succeeds, continue the recorded phase', text)
        control = prose(ROOT / 'runtime/workers/control.md')
        self.assertIn('moves the terminal state to `history:`, clears `terminal:`', control)
        self.assertIn('history:', CARD.read_text().split('## State', 1)[1])

    def test_late_questions_are_decided_reversibly_and_reported_first(self):
        text = prose(SKILL)
        self.assertIn('ends `blocked`', text)
        self.assertIn('split tickets also fail twice', text)
        self.assertIn('prefer the reversible direction', text)
        self.assertIn('record its basis and reversibility in the ledger', text)
        self.assertIn('The final report, in the conversation, leads with the open assumptions', text)


class AllowanceResume(unittest.TestCase):
    def test_an_allowance_pause_schedules_its_own_resume_and_asks_only_when_the_host_needs_approval(self):
        run = ' '.join(SKILL.read_text().split('## Run', 1)[1].split('\n## ', 1)[0].split())
        self.assertIn('Ending `paused-allowance`, schedule the resume, not the user', run)
        self.assertIn("set one timer through the host's native scheduler, named in its session part's Resume timer section, for after the reset of the window that drove the level", run)
        self.assertIn('the latest `resets_at` of the windows at 80% used or projected, or five minutes from now when none is', run)
        self.assertIn('that runs `autopilot --take-over --timed`', run)
        self.assertIn("record the time and the timer's handle on the card", run)
        # The confirmed card is what authorizes the timer, so the card's grants name it (ADR 0012).
        self.assertIn('The confirmed run card is the authorization', run)
        self.assertIn('authorized resume timer', CARD.read_text().split('## Granted actions', 1)[1].split('\n## ', 1)[0])
        self.assertIn("A host whose timer needs the user's approval keeps that prompt pending", run)
        self.assertIn('one with no scheduler gets the resume command in the report', run)

    def test_a_critical_provider_that_still_leaves_a_candidate_does_not_pause_the_run(self):
        # Rule: routing already omits a critical provider unless a layer includes it, so a run with an eligible
        # candidate for every needed job does not pause.
        run = prose(SKILL).split('## Run', 1)[1].split('## Decide without asking', 1)[0]
        self.assertIn('Routing leaves out the candidates of a `critical` provider', run)
        self.assertIn('leaves every needed job an eligible candidate does not pause the run', run)

    def test_a_timer_that_fires_while_still_limited_sets_the_next_only_for_a_later_reset(self):
        run = ' '.join(SKILL.read_text().split('## Run', 1)[1].split('\n## ', 1)[0].split())
        self.assertIn('If the allowance is still `critical` when the timer fires', run)
        self.assertIn('set the next timer only when the new reset is later than the one just waited for', run)
        self.assertIn('A take-over or a pause, by the timer or by the user, cancels a timer left over', run)

    def test_the_card_records_the_timer(self):
        self.assertIn('timer:', CARD.read_text().split('## State', 1)[1])


def timer_section(host, part='session'):
    text = (ROOT / f'hosts/{host}/{part}.md').read_text()
    return ' '.join(text.split('## Resume timer', 1)[1].split('\n## ', 1)[0].split())


class TimedResume(unittest.TestCase):
    def test_a_timer_resumes_only_the_card_that_is_still_waiting_on_it(self):
        start = ' '.join(SKILL.read_text().split('## Start', 1)[1].split('\n## ', 1)[0].split())
        self.assertIn('**`autopilot --take-over --timed`:** what a resume timer runs, as the user\'s own take-over, authorized on the card', start)
        self.assertIn('It resumes only a card that still ended `paused-allowance` with `timer:` set', start)
        self.assertIn("for any other state it reports the card's state and changes nothing", start)


class HostTimers(unittest.TestCase):
    def test_the_shared_text_names_no_runtime_tool_and_points_at_the_host_adapter(self):
        text = prose(SKILL)
        self.assertIn("through the host's native scheduler, named in its session part's Resume timer section", text)
        for tool in ('CronCreate', 'zloop_wake', 'launchd', 'crontab'):
            self.assertNotIn(tool, text)

    def test_claude_schedules_a_one_shot_cron_job_that_lasts_as_long_as_the_session(self):
        section = timer_section('claude')
        self.assertIn('`CronCreate` with `recurring: false`', section)
        self.assertIn("pinned to the reset's minute, hour, day and month", section)
        self.assertIn('`CronDelete`', section)

    def test_claude_prompts_in_plain_text_because_a_scheduled_prompt_cannot_run_a_user_only_skill(self):
        section = timer_section('claude')
        self.assertIn('A scheduled prompt cannot run a skill marked `disable-model-invocation`', section)
        self.assertIn("plain text that names the card and the plugin\'s autopilot skill file, by absolute path, and asks for its `--take-over --timed` procedure", section)

    def test_claude_describes_when_the_timer_survives_and_when_it_does_not(self):
        section = timer_section('claude')
        self.assertIn('Claude restores it when the same session is resumed with `claude --resume` or `claude --continue` before its time', section)
        self.assertIn('stops firing when the session exits', section)
        self.assertIn('a time that passed while it was closed is not caught up', section)
        self.assertIn('fires only while the session is idle', section)

    def test_pi_schedules_through_the_bootstrap_extensions_wake_tool(self):
        section = timer_section('pi')
        self.assertIn('`zloop_wake`', section)
        self.assertIn('`command` is `/skill:autopilot --take-over --timed`', section)
        self.assertIn('lost if Pi exits or replaces the extension (`/reload`, a new session)', section)
        self.assertIn('`cancel`', section)
        self.assertIn('Pi drops a wake that arrives while it compacts', section)
        self.assertIn('the card keeps the resume command', section)

    def test_codex_and_opencode_have_no_one_shot_timer_so_the_report_carries_the_resume_command(self):
        codex = timer_section('codex', 'workers')
        self.assertIn('Resume timer section of [workers.md](workers.md)', ' '.join((ROOT / 'hosts/codex/session.md').read_text().split()))
        self.assertIn("Codex's scheduled tasks are recurring and belong to the app, not the CLI", codex)
        self.assertIn('set no timer', codex)
        self.assertIn('`$zloop:autopilot --take-over`', codex)
        opencode = timer_section('opencode')
        self.assertIn('OpenCode has no built-in scheduler', opencode)
        self.assertIn('set no timer', opencode)
        for section in (codex, opencode):
            self.assertIn('and the time after which it can run', section)
            self.assertIn('install no operating-system timer unless the user asks', section)


class JumpIn(unittest.TestCase):
    def test_pause_ends_the_run_in_paused_by_user_with_the_users_words_and_the_stopped_phase(self):
        text = prose(SKILL)
        self.assertIn('**`autopilot --pause`:**', text)
        self.assertIn("Record `paused-by-user` with the user's words and the phase it stopped in", text)
        stop = SKILL.read_text().split('## Stop', 1)[1]
        self.assertRegex(stop, r'(?m)^- `paused-by-user`: the user took control with `--pause`')

    def test_while_paused_nothing_starts_lands_or_goes_out_and_the_user_is_asked(self):
        paused = ' '.join(SKILL.read_text().split('## While paused', 1)[1].split('\n## ', 1)[0].split())
        self.assertIn('start no worker', paused)
        self.assertIn('Workers already running finish, and their results wait unaccepted in the workstream\'s reports', paused)
        self.assertIn('Integrate, push and publish nothing', paused)
        self.assertIn('The card grants nothing until `--take-over`', paused)
        self.assertIn('ask the user what the next decision needs', paused)

    def test_taking_over_a_paused_card_keeps_what_the_user_did_and_decided_in_control(self):
        start = ' '.join(SKILL.read_text().split('## Start', 1)[1].split('\n## ', 1)[0].split())
        self.assertIn('take-over succeeds, continue the recorded phase', start)
        self.assertIn("After a user pause, record the user's decisions in the ledger with their words", start)
        self.assertIn('re-read the branch and board', start)

    def test_an_ordinary_message_mid_run_is_an_instruction_not_a_pause(self):
        run = ' '.join(SKILL.read_text().split('## Run', 1)[1].split('\n## ', 1)[0].split())
        self.assertIn('Record instructions received during the run in the ledger with their words and source', run)
        self.assertIn('Continue the phase unless the user invokes `--pause`', run)
        self.assertIn('Update the card with recorded words for authorized changes to its goal or criteria', run)
        self.assertIn('Record merge grants through [run controls](../../runtime/workers/control.md)', run)


class EffortLevels(unittest.TestCase):
    def test_the_card_records_both_levels_on_their_own_lines_at_the_defaults(self):
        # Rule: a run card always states the dispatch and review levels, defaults included, so the user confirms
        # them with the card. A card without them has no reader.
        state = CARD.read_text().split('## State', 1)[1]
        self.assertRegex(state, r'(?m)^dispatch-effort: medium$')
        self.assertRegex(state, r'(?m)^review-effort: high\b')
        # Rule: the direct path's level is on the card the review reads, stated once.
        self.assertIn('`low` on a direct card unless a level flag sets another', ' '.join(state.split()))

    def test_the_start_and_a_take_over_take_the_three_flags(self):
        # Rule: start and take-over declare the level flags; the card states start precedence, defaults and refusals.
        text = SKILL.read_text()
        hint = re.search(r'^argument-hint: (.+)$', text.split('---', 2)[1], re.M)
        assert hint, 'autopilot declares its argument hint'
        hint = hint.group(1)
        self.assertIn('<goal> [--effort low|medium|high|xhigh|max]', hint)
        self.assertIn('--take-over [--auto-merge] [--effort low|medium|high|xhigh|max]', hint)
        for flag in ('--dispatch-effort', '--review-effort'):
            self.assertEqual(hint.count(flag), 2, hint)
        start = prose(SKILL).split('## Start', 1)[1].split('## Run', 1)[0]
        self.assertIn('records both effort levels', start)
        # Flag precedence, defaults and refusals are exercised by test_autopilot_card.py.
        self.assertIn('autopilot_card.py confirm', prose(CARD))
        self.assertIn("the levels its setup recorded", prose(ROOT / 'skills/dispatch/SKILL.md'))

    def test_the_run_passes_both_levels_to_dispatch_beside_autofix(self):
        # Rule: dispatch receives the card's levels, and its handoff runs the review at the review level.
        run = prose(SKILL).split('## Run', 1)[1].split('## Decide without asking', 1)[0]
        self.assertIn('`--autofix`', run)
        self.assertIn('`--dispatch-effort <level>` and `--review-effort <level>`', run)

    def test_a_take_over_keeps_the_levels_unless_flags_are_given(self):
        # Rule: a take-over or a timed take-over keeps the card's levels; only level flags change them.
        control = prose(ROOT / 'runtime/workers/control.md')
        self.assertIn('take-over <card> [--effort <level>] [--dispatch-effort <level>] '
                      '[--review-effort <level>]', control)
        self.assertIn("keeps the card's levels unless a level flag is given", control)
        timed = SKILL.read_text().split('- **`autopilot --take-over --timed`:**', 1)[1].split('\n- **`--auto-merge`', 1)[0]
        self.assertIn("keeps the card's levels unchanged", ' '.join(timed.split()))


class Registration(unittest.TestCase):
    def test_only_the_user_starts_it_on_every_host(self):
        self.assertIn('disable-model-invocation: true', SKILL.read_text())
        policy = (ROOT / 'skills/autopilot/agents/openai.yaml').read_text()
        self.assertRegex(policy, r'(?m)^policy:\n  allow_implicit_invocation: false$')

    def test_decisions_follow_the_engineering_standard(self):
        first_read = re.search(r'^First read:.*?(?:\n\n|\Z)', SKILL.read_text(), re.M | re.S)
        assert first_read, 'autopilot has no First read paragraph'
        self.assertIn('](../../standards/engineering.md)', first_read.group(0))

    def test_pause_is_listed_where_users_see_the_command(self):
        hint = re.search(r'^argument-hint: (.+)$', SKILL.read_text().split('---', 2)[1], re.M)
        assert hint, 'autopilot declares its argument hint'
        hint = hint.group(1)
        self.assertIn('--take-over [--auto-merge] [--effort low|medium|high|xhigh|max]', hint)
        self.assertIn('| --pause', hint)
        self.assertIn('--pause', (ROOT / 'skills/autopilot/agents/openai.yaml').read_text())
        readme = next(l for l in (ROOT / 'README.md').read_text().splitlines() if l.startswith('| `autopilot` |'))
        self.assertIn('`--pause` to take control', readme)
        self.assertIn('`--effort` for both steps', readme)
        self.assertIn('`--dispatch-effort` and `--review-effort` per step', readme)
        self.assertIn('[terminal-state rule](SKILL.md#stop)', prose(CARD))

    def test_assume_is_listed_where_users_see_the_command(self):
        # Rule: `--assume` belongs to a start, never to a take-over, and shows wherever the command's flags do.
        hint = re.search(r'^argument-hint: (.+)$', SKILL.read_text().split('---', 2)[1], re.M).group(1)
        self.assertIn('[--assume] | --take-over', hint)
        self.assertEqual(hint.count('--assume'), 1, hint)
        self.assertIn('--assume', (ROOT / 'skills/autopilot/agents/openai.yaml').read_text())
        readme = next(l for l in (ROOT / 'README.md').read_text().splitlines() if l.startswith('| `autopilot` |'))
        self.assertIn('`--assume` to skip both at any size', readme)

    def test_the_command_is_listed_where_users_and_the_doc_checker_look(self):
        self.assertRegex((ROOT / 'README.md').read_text(), r'(?m)^\| `autopilot` \|')
        self.assertIn('[`/zloop:autopilot`](../autopilot/SKILL.md)', (ROOT / 'skills/brief/pipeline.md').read_text())
        architecture = json.loads((ROOT / '.agents/skills/writing-agent-docs/architecture.json').read_text())
        self.assertEqual(architecture['modules']['autopilot']['docs'], ['skills/autopilot/**/*.md'])
        level = next(i for i, names in enumerate(architecture['levels']) if 'autopilot' in names)
        for phase in ('align', 'refine', 'dispatch', 'review', 'pr'):
            below = next(i for i, names in enumerate(architecture['levels']) if phase in names)
            self.assertLess(level, below, f'autopilot must sit above {phase} to link it')


class TakeOverCommand(unittest.TestCase):
    def test_the_approval_path_says_an_agent_never_meets_a_humans_merge_gate_and_autopilot_runs_the_take_over_command(self):
        # Rule: a merge gate the repository declares for a human is never met by the agent; a take-over is scripted.
        approval = prose(ROOT / 'runtime/board/approval-path.md')
        self.assertIn('A merge gate the repository declares for a human is never met by the agent', approval)
        start = prose(SKILL).split('## Start', 1)[1].split('## Run', 1)[0]
        self.assertIn('[run controls](../../runtime/workers/control.md) for take-over and merge grants', start)
        self.assertIn('take-over succeeds, continue the recorded phase', start)
        control = prose(ROOT / 'runtime/workers/control.md')
        self.assertIn('python3 "<plugin_root>/scripts/autopilot_card.py" take-over <card> [--effort <level>]', control)
        self.assertIn('previous merge authorization, and retains the phase', control)
        phase = next(line for line in CARD.read_text().splitlines() if line.startswith('phase:'))
        self.assertNotIn('ended', phase)

    def test_the_command_starts_only_when_the_user_types_it(self):
        # Rule: a message that merely mentions autopilot is not an invocation.
        self.assertIn('Starts only when the user types the command; a message that mentions it is not one.',
                      ' '.join(SKILL.read_text().split()))

    def test_autopilot_never_widens_native_permissions(self):
        # Rule: the run never grants itself more than the host's native permissions allow.
        self.assertIn('Never widens native permissions.', ' '.join(SKILL.read_text().split()))

    def test_autopilot_sizes_the_work_first_and_takes_the_direct_path_only_for_one_or_two_tickets(self):
        # Rule: a small change costs no interview; anything larger takes the full path.
        start = SKILL.read_text().split('## Start', 1)[1].split('- **`autopilot --take-over`:**', 1)[0]
        for phrase in ('one or two tickets take the [direct path](run-card.md)', 'otherwise run [align]'):
            self.assertIn(phrase, ' '.join(start.split()))
        # Rule: the direct path skips only the interview and confirmation, never the rest of the loop.
        self.assertIn('[direct path](run-card.md), which skips only the interview and confirmation', ' '.join(start.split()))
        card = ' '.join(CARD.read_text().split())
        for phrase in ('by rule', 'mode: full | direct', 'independent review',
                       'a material question or pause-list action requires the full path'):
            self.assertIn(phrase, card)

    def test_the_interview_and_the_users_confirmation_are_the_full_paths_and_the_direct_path_keeps_align_and_refine(self):
        # Rule: the interview and the user's confirmation belong to the full path wherever autopilot is described; the
        # direct path has neither, yet still writes the brief and runs refine.
        text = SKILL.read_text()
        description = re.search(r'^description: (.+)$', text.split('---', 2)[1], re.M).group(1)
        self.assertIn('a small change skips both', description)
        skill = prose(SKILL)
        self.assertIn('the direct and assume paths have neither', skill)
        self.assertIn('the full path asks the user to confirm it once', skill)
        card = ' '.join(CARD.read_text().split())
        self.assertIn('A direct run still writes `alignment.md` (the brief with its Crew rows) and runs refine; '
                      'it skips only the interview and the confirmation round', card)
        self.assertEqual(skill.count('runs refine'), 0)
        glossary = (ROOT / 'GLOSSARY.md').read_text()
        autopilot = glossary.split('**Autopilot**:\n', 1)[1].split('\n_Avoid_', 1)[0]
        run_card = glossary.split('**Run card**:\n', 1)[1].split('\n_Avoid_', 1)[0]
        self.assertIn('without further questions', autopilot)
        self.assertIn('an interview (skipped for a small change, or by `--assume`)', autopilot)
        self.assertIn('user-confirmed or by rule (direct or assume path)', run_card)
        readme = next(l for l in (ROOT / 'README.md').read_text().splitlines() if l.startswith('| `autopilot` |'))
        self.assertIn('a small change skips both', readme)


class RuleContracts(unittest.TestCase):
    """A rule a script enforces: its one owning doc is found by the rule's marker, and the script behaves as the rule
    says. Rewording the owner passes; moving the marker or breaking the script fails."""

    CRITERIA = '## Acceptance criteria\n- [ ] Given x, then y.\n      Verify (agent): read it\n'
    STATE = ('## State\nconfirmed: {confirmed}\nsession: host-1\nauto-merge: no\nmode: full\n'
             'board: https://github.com/acme/widgets/issues\ndispatch-effort: medium\nreview-effort: high\n'
             'phase: refine\nterminal:\nhistory:\nevidence:\ntimer:\nresume: `autopilot --take-over`\n'
             'publish-probe: ok 2026-11-27T09:00:00Z acme/widgets\n')

    def test_each_script_backed_rule_has_one_owner_and_its_script_enforces_it(self):
        # Rule: a missing review level is `high`, and the autopilot card refuses a level outside the five.
        self.assertEqual(support.rule_owners('review.default-level'), [(ROOT / 'skills/review/levels.md', 'high')])
        default = review_target.parser().parse_args(['main', '--repo', '.']).effort
        self.assertEqual(default, 'high')
        self.assertIn(default, card.LEVELS)
        self.assertEqual(card.level('## State\nreview-effort: high\n', 'review-effort'), 'high')
        with self.assertRaises(SystemExit):
            card.level('## State\nreview-effort: ultra\n', 'review-effort')
        # Rule: no phase after align starts before the user's confirmation; dispatch and pr refuse a full card
        # confirmed by rule, and take the user's own confirmation.
        self.assertEqual(support.rule_owners('autopilot.confirm-before-phases'),
                         [(ROOT / 'skills/autopilot/SKILL.md', None)])
        with tempfile.TemporaryDirectory() as tmp:
            # An absolute card in a folder outside any repository: the verdict never depends on the checkout running it.
            path = Path(tmp).resolve() / '.scratch/run/autopilot.md'
            support.research_fixture(path.parent, [])
            path.write_text(self.CRITERIA)
            for value in ('dispatch', 'pr'):
                with self.assertRaises(SystemExit):
                    card.phase(path, self.STATE.format(confirmed='2026-11-06 by rule "go"'), value)
                confirmed = self.STATE.format(confirmed='2026-11-06 "go"')
                if value == 'pr':
                    with self.assertRaisesRegex(SystemExit,'delivery verification failed'):
                        card.phase(path,confirmed,value)
                else:
                    self.assertIn(f'\nphase: {value}\n',card.phase(path,confirmed,value))
        # Rule: a relayed confirmation delivers PR-only and cannot authorize auto-merge.
        self.assertEqual(support.rule_owners('board.relayed-card-delivers-pr-only'),
                         [(ROOT / 'runtime/board/approval-path.md', None)])
        with tempfile.TemporaryDirectory() as tmp:
            relay = support.run_card(Path(tmp) / '.scratch/run/autopilot.md', confirmed='no', mode='full',
                                     **{'dispatch-effort': 'medium', 'review-effort': 'high'})
            env = dict(support.without_host_sessions(), PI_SESSION_ID='pi-1')
            for name in ('T3CODE_THREAD_ID', 'T3_MCP_URL', 'T3_MCP_BEARER_TOKEN'):
                env.pop(name, None)
            command = [sys.executable, '-B', str(support.script('autopilot_card.py')), 'confirm', str(relay),
                       '--words', 'go', '--confirmed-by', 'relayed(Grok Bot)']
            asked = subprocess.run(command + ['--auto-merge'], env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(asked.returncode, 2, asked.stderr)
            self.assertIn('relayed confirmation cannot authorize auto-merge', asked.stderr)
            self.assertNotIn('delivery:', relay.read_text())
            confirmed = subprocess.run(command, env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(confirmed.returncode, 0, confirmed.stderr)
            self.assertIn('\ndelivery: pr-only\n', relay.read_text())
            self.assertIn('\nauto-merge: no\n', relay.read_text())

    def test_the_reserved_decisions_have_one_owner_and_an_assume_card_stays_pr_only(self):
        # Rule: one doc owns what is reserved for the user; the interview's filter, the design hold and autopilot's
        # pause list restate it only under a marker that links it.
        self.assertEqual(support.rule_owners('ask.reserved-decisions'), [(RESERVED, None)])
        for reader in ('runtime/interview/question-filter.md', 'runtime/workers/design-hold.md', 'skills/autopilot/SKILL.md'):
            with self.subTest(reader=reader):
                refs = [found for _, markers in support.check_docs.marked_blocks(ROOT / reader)
                        for kind, found, _, _ in markers if kind == 'rule-ref']
                self.assertIn('ask.reserved-decisions', refs)
        # Rule: an assume card is confirmed by rule with the command the user typed, delivers PR-only and takes no
        # merge grant.
        self.assertEqual(support.rule_owners('autopilot.assume-delivers-pr-only'), [(CARD, None)])
        with tempfile.TemporaryDirectory() as tmp:
            assume = support.run_card(Path(tmp) / '.scratch/run/autopilot.md', confirmed='no', mode='assume',
                                      **{'dispatch-effort': 'medium', 'review-effort': 'high'})
            env = dict(support.without_host_sessions(), PI_SESSION_ID='pi-1')
            for name in ('T3CODE_THREAD_ID', 'T3_MCP_URL', 'T3_MCP_BEARER_TOKEN'):
                env.pop(name, None)
            confirmed = subprocess.run([sys.executable, '-B', str(support.script('autopilot_card.py')), 'confirm',
                                        str(assume), '--words', 'ship it --assume'],
                                       env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(confirmed.returncode, 0, confirmed.stderr)
            state = card.state_fields(assume.read_text())
            self.assertRegex(state['confirmed'], r'^\S+ by rule "ship it --assume"$')
            self.assertEqual((state['delivery'], state['auto-merge']), ('pr-only', 'no'))
            with self.assertRaisesRegex(pr_safety.WaitingOnUser, 'an assume run delivers its PR for the user to merge'):
                pr_safety.require_merge_authority(state)

    def test_the_probe_refusal_has_one_owner_and_phase_enforces_it(self):
        # Rule: a card without an ok publish probe enters neither dispatch nor pr.
        self.assertEqual(support.rule_owners('pr.publish-probe-before-dispatch'), [(ROOT / 'standards/pr.md', None)])
        probed = self.STATE.format(confirmed='2026-11-06 "go"')
        unprobed = probed.replace('publish-probe: ok 2026-11-27T09:00:00Z acme/widgets\n', '')
        self.assertNotEqual(probed, unprobed)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve() / '.scratch/run/autopilot.md'
            support.research_fixture(path.parent, [])
            path.write_text(self.CRITERIA)
            for value in ('dispatch', 'pr'):
                with self.assertRaises(SystemExit):
                    card.phase(path, unprobed, value)
                if value == 'pr':
                    with self.assertRaisesRegex(SystemExit,'delivery verification failed'):
                        card.phase(path,probed,value)
                else:
                    self.assertIn(f'\nphase: {value}\n', card.phase(path, probed, value))


if __name__ == '__main__':
    unittest.main()

# Run card

Before writing any card with a named reviewer, run
`"<plugin_root>/.venv/bin/python" "<plugin_root>/scripts/reviewer_intake.py" --repo "<repo>" --host <host> "<name>"`.
If the plugin environment is absent, replace the interpreter with a Python that
has the dependencies in `<plugin_root>/requirements.txt` installed.
For an [external reviewer](../../runtime/board/project-loop.md#external-reviewer), supply
`--evidence "<required verdict form>"`. Refuse the card on failure. Record the result
in the existing mandate and preserve each required exact-head verdict as a separate gate.

<!-- rule-ref: board.relayed-card-delivers-pr-only -->
The file autopilot writes to `.scratch/<slug>/autopilot.md` before it goes hands-off.
It holds what the run may do and when it ends, so the stop condition survives
compaction. Use `autopilot_card.py confirm <card> --words "<user words>"` from the
active session and `autopilot_card.py phase <card> <phase>` for transitions, which need no one's approval.
Record the original words and their source in the ledger. For full cards the
[human intent gate](../../runtime/workers/control.md#verify-human-intent) verifies
and records direct human confirmation. Run its intent probe before the full path's interview: with no
proof, tell the user before asking anything, and ask for the confirmation only in the form it prints. A message of the
user's that a relay brings is proven with `--authorize`, then `--message`, and counts as theirs. A relay without that proof uses
`--confirmed-by 'relayed(Agent Name)'` and records [PR-only delivery](../../runtime/board/approval-path.md#automated-merge).

Size the work under [autopilot](SKILL.md). A direct run still writes `alignment.md`
(the brief with its Crew rows) and runs refine; it skips only the interview and the
confirmation round for PR delivery. Local delivery still requires human confirmation.
Both keep required checks and independent review.
Record the original goal with `confirm`; a material question or pause-list action
requires the full path.

<!-- rule-ref: ask.reserved-decisions -->
<!-- rule: autopilot.assume-delivers-pr-only -->
An assume run is one the user started with `--assume`, at any size. It differs from a
direct run in two ways. Align settles each
[reserved decision](../../runtime/ask/reserved.md) it would have asked as a hands-off
run does: an assumable one becomes a ledger assumption listed under the card's
Assumptions, and a grant-only one ends the run `waiting-on-user`. And the run publishes
only a PR and takes no merge grant: set `mode: assume` and confirm with the command the
user typed, `--assume` included, and `confirm` records `by rule` and `delivery: pr-only`.

Use the skill's [pause list](SKILL.md#decide-without-asking) and
[terminal-state rule](SKILL.md#stop). Record mandate-specific restrictions on the card.
Set `delivery: pr-only` when the mandate requires a PR. For network restrictions,
use the [routing policy](../../runtime/routing/choose.md#local-capacity).
Record a typed or relayed merge grant through managed control under the
[approval path](../../runtime/board/approval-path.md).

```markdown
# <slug> — autopilot run card

## Goal
The user's goal, in their words, with its ledger IDs. The approval card quotes this first paragraph.

## Acceptance criteria
- [ ] Given <state>, when <action>, then <observable outcome>.
      Verify (code|agent|user): <command, test or the user's check>

## Stop condition
The applicable autopilot terminal state and its evidence.

## Granted actions
The phases and external actions granted for this run, including any authorized resume timer or merge, and what the
grant lines in State pre-authorize.

## Pause list
The applicable autopilot pause list and this mandate's reserved actions.

## Assumptions
Decisions made without the user are rows in `.scratch/<slug>/ledger.md`; open ones listed here, the most consequential first.

## State
confirmed: no | <date> "<the user's words>"
session: <bound host session IDs, comma-separated>
auto-merge: no
mode: full | direct | assume   (`direct`: one or two tickets, no interview; `assume`: the user's `--assume`, no interview; both default to `by rule`, but local direct delivery and `--auto-merge` require `--confirmed-by human`)
board: local | <the tracker's URL>
dispatch-effort: medium
review-effort: high   (`low` on a direct card unless a level flag sets another)
phase: align | refine | dispatch | pr   (the phase the run is in; kept at the one it stopped in when it ends)
terminal: <state, once ended>
history: <earlier terminal states, each with its date, kept on take-over>
evidence: <commit, report, PR URL>
timer: <resume time and the timer's handle, while `paused-allowance` waits on one>
resume: `autopilot --take-over` after <what the user must do>
```

## Pre-authorization

The owner's confirmation of the card is the one ask for the actions its `grant:` lists. Draft the three grant lines
before confirmation, so the owner sees them; leave them out for no grant:

```markdown
grant: <actions from confirm, take-over, local-delivery, merge>
grant-scope: <owner/repo> <base> | local   (the merge's repository and base, or local delivery)
grant-until: <the UTC time the grant ends, YYYY-MM-DDTHH:MM:SSZ>
```

A confirmation in the owner's own word, typed or proven, writes `grant-binding:` over the run's slug, the goal, criteria,
Stop condition, Granted actions, Pause list, the confirmation, `mode:`, `board:`, `delivery:`, the bound sessions and those lines; a
take-over renews it for the sessions it binds. `confirm` refuses
grant lines on a by-rule, assume or unproven relayed confirmation, duplicate bound sections, an expiry already past, and `deploy` or `publish`,
which are asked each time at the exact head. While the binding holds and the grant has not expired, `confirm` of the
unchanged card (with no `--words` or `--confirmed-by`: those are a new answer to prove), `take-over`, `run_control.py resume --grant`, local
delivery and one `run_control.py merge` proceed with no ask from a session or T3 conversation the card binds, except a
take-over of a run the user paused or whose submitted merge is not recorded yet. A grant that
does not list `local-delivery` leaves local delivery to the confirmation receipt, which any session can deliver on; one that
lists it refuses a session the card does not bind. Adding, changing or deleting grant lines after confirmation voids the local receipt (receipts written before grant lines were bound must be confirmed again). Outside the grant each other action asks as it would without one. Before adoption, renew it
by changing `grant-until:` and having the owner confirm the card again; an adopted run past its grant asks as it would
without one (a typed `--take-over [--auto-merge]` or a proven message), except a local delivery its grant listed,
which then needs a fresh card the owner confirms.

Entering dispatch saves the acceptance criteria. One added later joins them at the next review; a saved one stays
owed until a reviewer records where the user [withdrew it](../review/report.md#the-criteria-record).

`confirmed-by:` and `delivery:` are optional State fields. Write each at most once.
`delivery:` is `pr-only` or `local`. A run chooses `delivery: local` in the draft, before confirmation, to deliver
locally in a repository that has remotes; without the field, only a repository with no remotes takes the local route.
A failed GitHub probe never selects it. An explicit local card must pass a local probe and cannot grant auto-merge.
<!-- rule-ref: pr.publish-probe-before-dispatch -->
`publish-probe:` is an optional State field that `publish_probe.py <card>` writes, as
`<ok|failed> <UTC time> <local, GitHub owner/repo or reason>`; `autopilot_card.py phase` enforces the
[PR standard's rule](../../standards/pr.md#probe-the-publish-route-first) on it.

An `ok <UTC time> local` result requires a full or direct card with `confirmed-by: human`,
a local board and no PR-only restriction; the user's proven relayed message counts as that human. `confirm` refuses an
unproven relay's, by-rule or assume confirmation of a `delivery: local` card, and one read from the session's own record
(`--native`) unless the T3 conversation the card names hosts that session; an unconfirmed card that names none
takes the one hosting the session. For direct mode use `confirm --confirmed-by human`
with the user's words. For these cards, a human confirmation saves
`local-confirmation.json` beside the card; one read from the session's own record saves it only under that same
condition. Check for it before adoption. An active card may be adopted before probing, but delivery requires a passing probe.
If the receipt is missing, confirm again only on an unmanaged human or by-rule card
in its original bound T3 thread. With no current binding or an adopted card, record
the blocker and confirm a fresh card in T3. Preserve any PR-only restriction.
A failed probe with a local confirmation receipt sets `publish-route: pending-local`.
Retry after fixing the checkout.
A local success sets `publish-route: local`. Only a successful GitHub probe switches it
back to GitHub. Phase changes to dispatch or pr and the Stop hook recheck
eligibility and the [checkout](../../standards/pr.md#probe-the-publish-route-first).
Repeat the probe after changes. Only [local delivery](../pr/SKILL.md#delivery-without-a-pr)
can complete this route.

After the draft, only `confirm` records a confirmation and only `phase` moves the phase.
On a card not adopted under managed control, the stop hook holds the session the card
names on a `confirmed:` value `confirm` could not have written and, while the run has no
terminal state, on `dispatch` or `pr` without a passing publish probe.

The user's typed `--auto-merge`, or their proven relayed message, is the merge grant: record it with the
[managed take-over](../../runtime/workers/control.md#take-over-a-managed-run). A grant that lists `merge` needs no
recording: `merge` uses it at one submission.

On transfer verify alignment against the [handoff](../../runtime/workers/control.md), restore missing originals and refresh the board before resuming. A recovery probe grants no phase advance.

# Decisions

The binding decisions of this repository, newest last. Format, statuses and supersession:
[ADRs](../../runtime/domain/adr.md); this index: [ADR index](../../runtime/domain/adr-index.md).

## Accepted
- [0001](0001-adr-numbers-are-checked-on-main.md) `ADR numbers are re-checked on main when an effort lands`: number on the branch, re-check against the fetched `main` before review, renumber on a collision.
- [0002](0002-grilling-asks-principles-only.md) Grilling never asks the user about implementation detail: principles and material forks only, at every depth; the agent shows material choices for veto.
- [0003](0003-adrs-record-what-others-follow.md) An ADR records a decision others must follow, or one that passes the three tests: bare rules go to the rules file.
- [0004](0004-adrs-are-superseded-never-rewritten.md) ADRs are superseded, never rewritten: the old ADR's status line is its only edit; a partial overrule supersedes the whole.
- [0005](0005-the-adr-index-is-the-current-state.md) The ADR index is the current-state view: updated in the same commit, checked with `--index`, read first.
- [0006](0006-adr-statuses-have-no-proposed.md) ADR statuses have no proposed: accepted, superseded by ADR-NNNN or deprecated; the user's yes accepts.
- [0007](0007-builders-work-test-first-from-our-own-standard.md) Builders work test-first from our own standard, and tests protect business rules: one rule at a time, each test names its business rule and fails when that rule breaks; coverage means rules, not lines.
- [0008](0008-builders-refactor-after-green-within-the-ticket.md) Builders refactor after green, within the ticket: the ticket's own code, within its scope; a wider refactor goes to review.
- [0009](0009-the-framework-depends-on-no-external-skill-package.md) The framework depends on no external skill package: no manifest dependency, its own procedures under its own names, guarded by a repository-wide test.
- [0010](0010-autopilot-merges-only-through-the-normal-path.md) Autopilot merges only through the repository's normal path: only with `--auto-merge`, once required checks and the approval path are satisfied, never by admin override or self-approval.
- [0011](0011-the-engineering-standard-is-extended-never-overridden.md) The engineering standard is extended, never overridden: docs that link it add rules for their own decisions and never relax a principle.
- [0012](0012-an-autopilot-resume-timer-is-the-users-own-take-over.md) An autopilot resume timer is the user's own take-over: authorized on the run card, it runs `--take-over --timed` and resumes only a card still waiting on it; a pause or take-over cancels it.
- [0013](0013-no-backward-compatibility-before-a-stable-release.md) No backward compatibility before a stable release: one switch, no alias, fallback, reader of the old form or migration, until zloop declares a stable release.
- [0014](0014-the-doc-checker-enforces-the-glossary.md) The doc checker enforces the glossary: an _Avoid_ phrase in an agent doc is an error naming the term to write; a quoted phrase passes.
- [0015](0015-effort-levels-scale-thoroughness-above-a-fixed-floor.md) Effort levels scale thoroughness above a fixed floor: a missing level is the default, never the one used last.
- [0016](0016-a-worker-counts-only-with-its-own-session-record.md) A worker counts only with its own session record: its startup and reply are read from that record, and a review cannot end without its configured reviewer.
- [0017](0017-zloop-does-not-police-hand-edits-of-its-worker-records.md) zloop does not police hand edits of its worker records: a gap reachable through zloop's commands is closed where the record is written; a hand edit gets no tamper check or reminder.
- [0018](0018-tickets-land-by-rebase-proven-by-patch-equivalence.md) Tickets land by rebase and fast-forward, proven by patch equivalence: no merge commit from a local ticket branch, and the done check compares each commit's change, not its id.
- [0019](0019-titles-follow-gits-summary-line-convention.md) Titles follow git's summary-line convention: one standard for ticket, commit and PR titles, a branch named from the title's words, scripts refusing what they can check.
- [0020](0020-small-work-finishes-without-an-interview.md) Small work finishes without an interview or confirmation: one or two tickets with no pause-list action or material question run on a card confirmed by rule, keeping the required checks and one review.
- [0021](0021-opencode-workers-run-through-herdr-on-a-private-server.md) OpenCode workers run through Herdr on a private server: one `opencode serve` per worker that shares the user's data folder for logins and stops when its pane is gone; native-subagent routes are refused.
- [0022](0022-opencode-workers-run-inside-an-os-sandbox.md) OpenCode workers run inside an OS sandbox: the server runs under `sandbox-exec` with the route's writable paths, and a launch whose sandbox cannot be proven enforced is refused.
- [0023](0023-worker-transports-follow-the-same-framework-rules.md) Worker transports follow the same framework rules: every transport registers, submits, waits for, collects and retires a worker by the same rules and differs only in the means; a difference stands only where a transport lacks the means, and the code says so.
- [0024](0024-the-control-record-owns-the-managed-run-card.md) The control record owns the managed run card: readers use its projection across interrupted publication, and unrelated view edits require reconciliation against a reviewed hash.
- [0025](0025-the-user-is-reached-for-context-or-authority.md) The user is reached for context or authority, and assume replaces authority tiers: a reserved decision is assumable or grant-only; `autopilot --assume` records assumptions instead of asking and delivers only a PR, with no merge grant.
- [0030](0030-the-owners-message-counts-whoever-relays-it.md) The owner's message counts, whoever relays it: at every gate, once the gate has checked that the owner's account sent it after the action was asked for; one message authorizes one action, and what the owner types still counts.
- [0031](0031-reviewers-prove-criteria-the-pr-lists-gaps.md) Reviewers prove criteria, the PR lists gaps: criteria are saved when building starts, a worker who did not write the change judges each, missing proof is listed in the PR and blocks only `delivered` and a merge typed before the PR opened; a Research Pack still comes first.
- [0032](0032-moving-a-phase-carries-no-authority.md) Moving a phase carries no authority: a run goes from align to pr without asking the owner; confirmation, take-over, local delivery, merge, deploy and publish keep their gates.

## Superseded
- [0026](0026-the-typed-auto-merge-flag-is-the-merge-grant.md) The typed `--auto-merge` flag is the merge grant: read from the bound host's conversation record, checked against T3's origin where T3 can say, merged through GitHub with the reviewed head pinned once GitHub reports `clean`. Superseded by [0030](0030-the-owners-message-counts-whoever-relays-it.md).
- [0027](0027-a-session-record-proves-human-intent.md) A session's own record proves human intent where T3 cannot say: a session holding T3's credential keeps the read-back from T3; any other proves a full-card confirmation or a legacy take-over by the user's own message in its conversation record, newer than the card's last change. Superseded by [0028](0028-a-persons-typed-take-over-proves-it-in-t3.md).
- [0028](0028-a-persons-typed-take-over-proves-it-in-t3.md) A person's typed take-over proves it in T3; elsewhere the session's own record proves human intent: in T3 a legacy take-over passes on the `autopilot --take-over` a person typed in the app to start the turn, after the card's last change, and a full-card confirmation on the gate's text; any other session proves either by the user's own message in its conversation record, newer than the card's last change. Superseded by [0030](0030-the-owners-message-counts-whoever-relays-it.md).
- [0029](0029-bind-decisions-and-delivery-to-evidence.md) Bind direction and completion to evidence the owner can inspect: require a Research Pack at Intent and current proof at Delivery. Superseded by [0031](0031-reviewers-prove-criteria-the-pr-lists-gaps.md).

## Deprecated

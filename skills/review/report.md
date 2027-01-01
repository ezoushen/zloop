# Review report

`review_target.py` writes the report outside disposable worktrees. For attribution,
follow the [routing decision contract](../../runtime/routing/report.md).
Front matter uses literal scalars, never quoted placeholders in a finished report.
`review_by` and `e2e_by` name the collected worker attempts (one, or a list) whose own
reports gave those statuses at those heads. Checks the orchestrator ran itself count once a reviewer or
e2e-gate worker confirms their run_check logs; with `review_by: local`, `e2e_by` names the logs.
At `xhigh` and `max`, `review_by` names every angle and sweep attempt of the last round. The passes before it stay in the lifecycle state, where the gate joins them
([full reads and delta passes](levels.md#full-reads-and-delta-passes)).
The delivery gate takes each status only from them. A workstream the
user ran directly on main adds `workstream_branch: main`; the gate reads `feat/<slug>` otherwise.
`autofix` is `true` only when repairs are authorized; while it is unset, dispatch's
`--autofix` counts. `blocker` names the concrete blocker
that stops delivery, and is `none` once nothing does. The stop hooks read both fields:

```markdown
---
autofix: <true|false>
blocker: none
review_status: incomplete
review_level: <low|medium|high|xhigh|max>
documentation_status: incomplete
review_head: <40-hex commit>
review_base: <40-hex base tip>
review_diff_base: <40-hex merge base>
e2e_status: not-run
e2e_head: none
review_by: none
e2e_by: none
---

## Scope and priorities
Repository, target/PR URL, worktree, local repair branch if any, entry point, initial head.
Problem, current/proposed behavior, approach and tradeoffs, allowed changes and non-goals.
When the change was explained first: the consequential discussion, user direction and
remaining questions.
User decisions and priority rules, each with its source; unresolved decisions.
Which priorities are accepted versus provisional. Do not invent approval.
Comment policy: draft/confirm/post, initiating request/source, and whether posting
permission covers this invocation, ongoing review rounds or only specified IDs.
Effort level: the [level](levels.md) the review ran at and what that level left out.
Resolved worker profile/source, executor/settings, handles and completion/blockers.
For configured pools/session overrides: the routing decision,
including proposer, accepting/overriding orchestrator, method, evidence and
previous → requested settings. Include root session ID, policy source,
requested/confirmed settings and runtime identity. Record
accepted outcomes, classified failures, switch reasons and available time/usage
evidence with the relevant assignment; preserve prior attempts across switches.
Absolute evidence directory outside disposable worktrees; all retained links resolve.
For phase checkpoints, record the family, phase assignment, checkpoint ID and
decision ID or skip reason. Check each reached boundary before
its handoff; a worker-selection record does not account for recovery.
For consulted boundaries include the host action, outcome or pending state, and
the journal completeness result or explicit capture gap.

## Coverage
| Layer | File / behavior / consumer | Revision / decision source | Status | Evidence or blocking dependency |
|---|---|---|---|---|
Direction, scope/blast radius and implementation have separate coverage. Record
why preserved evidence still applies and what invalidated reopened items.
Security/testability/integrity/maintainability apply within relevant layer coverage.

### Documentation gate
For the pinned review head: affected comments/API docs, their contract claims and
evidence against requirements/code/callers; include examples, references and any
required documentation checks. Record unresolved defects or coverage gaps.
If nothing is affected, state the inspected scope and why no documentation
obligation applies. `passed` requires that evidence and no unresolved obligations;
otherwise use `findings` or `incomplete`. Confirmed in-scope defects are hard blockers.

## Review round 1
### Direction and scope
Consolidated findings/decisions and the lower coverage they unblock or block.
### Standards
Complete findings from the Standards axis.
### Spec
Complete findings from the Spec axis, or the missing-spec limitation.
## Follow-ups
| ID | Location | Evidence, concern and impact | Why outside scope | Decision needed | Status |
|---|---|---|---|---|---|
Keep across rounds; promotion requires recorded user direction.

## Fixed round 1
Only when repairs ran: finding IDs, commits, original repros and required checks.

## Comment drafts
Review summary, then one entry per actionable in-scope root cause:
ID, priority/source, type, path, side, line, commit, evidence, impact, requested action.
Broad design questions stay in the summary. No remote submission implied.

## Publication
Local-only, awaiting confirmation, posted, partial or blocked. Record previewed
revision/batch, user approval or direct-post request, posted IDs/URLs and commit,
withheld items and uncertain responses needing reconciliation. Publication status
is independent of review completeness. Preserve records across subsequent rounds.

## E2E
Required for autofix: validated head, applicable checks and their scope sources,
commands/exits, artifacts and timestamps. For each check record reuse/execute and
why, expected versus observed activity, and any invalid-run condition. Reused
evidence retains its execution head/source and the code/input/environment comparison.
Record exclusions, explicit project omissions and unavailable or failed checks.
On pause/resume retain completed iterations and the remaining work; explain any
required restart. Distinguish execution, resource queueing and user-paused time.
For each unfinished gate: next action and responsible job, or concrete blocker.
Read-only review may leave this not-run; autofix completes verification or records
failed/incomplete status with concrete blockers. Never invent a passing run.

## Criteria
For an autopilot run: one row per acceptance criterion, by the rules below.

## Findings
The report's last section: only the record's rows, by the rules below.
```

## The criteria record

An autopilot run's pull request lists what nobody has proven, and the run ends only once every criterion is. Say
which under `## Criteria`, one JSON object per line:

```json
{"criterion": 1, "result": "proven", "evidence": ["reports/evidence/e2e/restart.log"]}
{"criterion": 2, "result": "unproven", "note": "no run restarts the app after the edit"}
```

- `criterion`: its number in `next_tickets.py --repo <repo> <slug> --criteria`.
- `result`: `proven` when evidence you opened shows the outcome the criterion promises; `unproven`, with what is
  missing in `note`; `ci` when all that is missing is the pull request and its checks; `dropped`, with the ledger row
  where the user withdrew it in `note`.
- `evidence`: each file you opened, by its path in the workstream or the reviewed worktree, or an absolute path. Saved
  output counts without running the check again. Evidence from an earlier commit or another workstream counts when
  nothing it depends on differs; say why in `note`.

A clean review with the `angle` `all` or `sweep` judges every criterion, in a delta pass too.
An `unproven` row keeps no review from `clean`: a defect is a finding, and `incomplete` is for what the review itself did not cover.

## The findings record

The report ends with `## Findings` and one JSON object per candidate, each on its own line, dismissed and unproven
candidates included (at `low`, the reported ones), with nothing after them. The [schema](../../schemas/finding.schema.json) says what each field
holds; read it before the first row:

```json
{"id": "F-1", "axis": "spec", "scope": "new in this change", "priority": "P1, alignment A3", "verdict": "CONFIRMED", "trace": "an empty list reaches max(), which raises", "disposition": "comment", "class": "empty input not handled", "anchor": {"file": "src/stats.py", "line": 12, "text": "return max(values)"}, "instances": ["src/stats.py:30"], "search": "git grep -nE 'max\\(|min\\('"}
```

- `id`: one finding keeps its ID, class and file across rounds and reviewers. One of several reviewers of a run puts
  its angle, and at `max` its module, before each new ID: `security-F-1`.
- `anchor`: copy `text` from that line of the reviewed commit. For something missing or deleted, anchor the line that
  should have it or that replaced it.
- `disposition`: `dismissed` closes a disproved or unproven candidate, `fixed` one whose repair you checked; no
  evidence by vote. An accepted exception is `dismissed`, names its deciding source in `trace` and keeps CONFIRMED.
- `cause`, for each open row after round 1: `introduced` by a repair or merge, left by an `incomplete-repair`,
  `same-class` as an earlier finding, plainly `missed`, `new-evidence`, `changed-scope` or `unknown`.
- `common_cause` and `approach`, for each open row from the fourth round on: a round is one reviewed commit.
- Identify mandatory blockers separately from repair priority: for a blocker, `priority` names the exact violated
  contract or standard and its source. For a proposed change, `trace` gives its effect on the intended successful
  scenario and affected callers, with evidence or the gap.
- Keep in-scope design dependencies in the record and in Coverage until resolved.

Collection refuses a row that breaks the schema, whose anchor is not at the reviewed commit, that repeats another's
anchor and class or whose ID another report gave to another finding (a declined review keeps its IDs so a running
repair's ID cannot be reused for another finding), a `review_status` of `findings` without an open row, and one of
`clean` beside an unresolved CONFIRMED row (`comment`, `question` or `blocked`) or, with the `angle`
`all` or `sweep`, omitting an earlier round's open CONFIRMED finding not already settled at the same commit (one state
file tracks one reviewed branch, so amended or rebased rounds stay in the same sequence and unrelated branches belong
in separate state files). A closed
finding returns only under its own ID with a `trace` not used in any earlier round (collection compares the trace text,
not whether it proves the claim). With repairs authorized, CONFIRMED rows with the disposition `comment` become the
repair plan; one from a review of the repaired commit or a later one is outstanding again.

Add numbered rounds as needed; don't overwrite previous evidence. The report is
the durable record, not the conversational word limit. A complete review with open
findings is `findings`; a gap in coverage or required evidence is `incomplete`.

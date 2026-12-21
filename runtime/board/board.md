# Board operations

Contents:
- [Local Markdown board](#local-markdown-board)
- [Remote board](#remote-board)
- [Delivery gate for either board](#delivery-gate-for-either-board)
- [Overall scope and batches](scope.md)
- [Slicing tickets](slicing.md)

Choose the project's configured tracker under the runtime bootstrap's conventions.
Use one board for a workstream. A remote board never requires `.scratch/*/issues`,
local ticket front matter, or `next_tickets.py`. Local reports, alignment and
worker recovery notes are evidence, not a ticket mirror.

## Local Markdown board

Only for projects using local tickets: run
`python3 "<plugin_root>/scripts/next_tickets.py" --repo "<repo>" [slug]`
with `--max-live <runtime ceiling>` on scheduling calls. This board uses
`.scratch/<slug>/issues/NN-<title>.md`. An omitted slug selects all local workstreams;
a supplied slug never widens. `TICKET_PRIORITY=a,b` orders workstreams when requested.
Also apply [shared capacity](../resources/capacity.md) across
known account users; `--max-live` sees this board's workers, not every service client.

| Flag | Use |
|---|---|
| no action flag | candidates (scheduling calls still take `--max-live`) |
| `--check` | validation, including that each done ticket carries its acceptance |
| `--counts` | counts |
| `--set <ticket> status=<state>` or `worker=<id>` | runtime state; `status=blocked` also takes a new `blocker=<reason>`, which the ticket's front matter keeps until it leaves `blocked` |
| `--new "<title>"` with a slug, `--blocked-by <ticket>`, `--touches <area>` | the workstream's next ticket from the template |
| `--accept <ticket>` | structural evidence checks and standing measurements |
| `--accept <ticket> --delivered-by <url>` (repeatable) | `gh` must report each PR merged with a merge commit and each CI run completed and successful; `status=done` asks again |
| `--delivery` | the structural delivery gate, which names each failing field |
| `--orchestrate` | bind the calling session as the workstream's orchestrator, a lease that another owner's bind leaves intact; `--take-over` transfers it |

Read and judge the evidence after those checks.
Ordinary issue history without machine ticket metadata is not enrolled in this
board. Malformed machine tickets remain errors; `--board` exposes invalid statuses
and `--set` repairs them. Scheduling still validates all enrolled workstreams so a slug
cannot bypass dependencies, area locks, device reservations or live capacity.
`--set` permits these status changes in addition to retrying the current status.

| Current status | Other allowed statuses |
|---|---|
| `ready` | `implementing`, `blocked`, `done` |
| `blocked` | `ready`, `implementing`, `done` |
| `implementing` | `ready`, `reviewing`, `fixing`, `verifying`, `blocked`, `done` |
| `reviewing` | `implementing`, `fixing`, `verifying`, `blocked`, `done` |
| `fixing` | `implementing`, `reviewing`, `verifying`, `blocked`, `done` |
| `verifying` | `fixing`, `blocked`, `done` |
| `done` | `verifying`, `blocked` |

Moving to `done` requires landed local acceptance or verified external delivery.
A failed local reacceptance moves a done ticket to `blocked` if it loses its last
acceptance. Ticket updates are serialized and published as complete files.
If the ticket changes during an acceptance check, reload it and rerun `--accept`.

For E2E, check `--can-verify <ticket>` before temporarily setting a done sentinel
to `verifying`; restore `done` after completion/failure and actual device release; the way back is the ordinary done gate.

## Remote board

Use the existing CLI or connector directly. Resolve the supplied project, milestone,
parent issue, issue ID or URL within the configured destination. Without an argument,
use the project's established dispatch queue; do not select every issue in a
workspace. An ambiguous queue needs alignment. Fetch all pages and blocking links
needed for that scope; a partial query or access failure is not an empty board.

For an unfamiliar CLI or changed version, check its supported query fields and
operations before composing the board query. Cache that capability result until
the tool changes. If an optional field is unsupported, use a supported query or
equivalent native operation. If required ownership, status or dependency facts
cannot be fetched, keep that uncertainty explicit and block affected selection;
an API/field error never means there are no issues or dependencies. Do not upgrade
or replace project tooling just to obtain an optional field.

Read scope, acceptance criteria, priorities, ownership, dependencies and statuses
from canonical issues. Preserve native IDs and relationships. Map workflow states
by the project's meanings, not guessed label names; don't add zloop fields or
labels. Reject cycles and unresolved dependencies. An external blocker may stay
external: verify its delivery/integration evidence or keep the dependent blocked.
A closed/cancelled issue alone is not proof its prerequisite code was delivered.

Select ready, unassigned work in the accepted priority order after dependencies,
cross-workstream integration, capacity and area conflicts are checked. Read ongoing
work outside the selected scope only to detect relevant conflicts; do not schedule
or modify it. Unknown ownership/resource use blocks the affected candidate.
Re-read before claiming an issue; use the project's assignment/claim convention
and verify success before starting a worker. On a concurrent human change,
reconcile rather than overwrite. Only the orchestrator updates the board, within
existing authorization. Report a failed update and reconcile before retrying.
Before every state-changing update, refresh the issue's current accepted scope,
owner and status. Dependency cleanup owns its dependency evidence; it does not own
a dependent workstream's readiness. Use that workstream's current owner and convention,
and verify mutually exclusive states after updating. Never replay an old readiness
instruction over a newer alignment or leave contradictory readiness labels.

Record native issue ID/URL, agent ID, branch/worktree, starting/accepted commit,
execution phase, attempts, report path and active area/device reservations in
`.scratch/<slug>/reports/dispatch.md` (or the project's existing dispatch log).
Update this record at launch, acceptance, integration and failure, before waiting
or yielding. Reconcile conflicting log, board, worker and Git evidence before the
next selection; a stale live row must not strand integrated work or cause a duplicate
assignment. Keep unresolved discrepancies explicit rather than overwriting them.
Do not copy issue bodies into local tickets. On resume, reconstruct execution
from that log, Git and native worker status; re-read requirements from the tracker.
Use the project branch convention; otherwise generate the branch and worktree with
`title_rules.py --branch '<issue title>' --slug <slug>`. A stable filesystem-safe issue key (for example `eng-123` or `gh-123`) replaces local `NN` in
report names only.

Acceptance requires the worker report's original base, each criterion's evidence,
required checks, and reported commits verified on the branch the report records:
the workstream branch for a ticket the orchestrator ran inline, otherwise the assigned one. Confirm
integration into the workstream branch before recording implementation complete.
Apply remote status changes at the project's milestones: implementation complete
can remain In Review until merge. Compute execution counts from those verified
milestones plus the current scoped queue, so an implemented issue awaiting review
is neither redispatched nor falsely reported as remotely closed.

Before E2E, reconcile active workers and device reservations across this checkout's
dispatch logs; reserve the required devices there, release after actual teardown, and
retain interrupted reservations until reconciled. Never change a remote issue's
status just to reserve a device. One orchestrator owns this checkout; use any
existing project resource reservation mechanism as well.

## Delivery gate for either board

Verify all selected work is implemented and integrated, with no unresolved required
work or reservation, and that the
[ADR number check](../domain/adr.md#deliver-a-workstreams-decisions) passes on the workstream branch. Require `review_status: clean`, `documentation_status: passed`,
`e2e_status: passed`, and
`review_head`/`e2e_head` equal to the current workstream branch commit, and
`review_by`/`e2e_by` naming the worker attempts that produced them. With `workstream_branch: main`
the reviewed head must instead be an ancestor of the current `main`, which keeps moving;
later commits on `main` are not covered by that evidence. Verify
`review_base` resolves and its unique merge base with that head equals
`review_diff_base`; inspect coverage, accepted decisions and actual check/artifact
evidence. Missing or stale evidence fails the gate. For either board run
`next_tickets.py --repo <repo> <slug> --delivery` immediately before each
publication. Add `--completion` for terminal states, including local delivery.
Refresh the named tracker in `ZLOOP_NATIVE_BOARD` with its dependency map,
`criteria` mapping native IDs to acceptance digests and `done` listing completed IDs.
Keep native criteria in frozen sources without creating local tickets.
Freeze required hosted results as completion rows for PR delivery. Retain
the observed checks on the published SHA. Only a local route can omit them.

Recheck all selected decisions and predecessors. Pin `research_sha256` to the
PR research binding's sha256, or the canonical digest of the whole binding
when it includes external dependencies. Render both reports at the reviewed
head for each phase. Restore the original freeze, receipt paths and Git
records after transfer or rerun. A missing file, changed dependency or
reopened premise blocks delivery even with a fresh report.

Snapshot-based check evidence can validate that final head only after the host
records [relevant-input equivalence](../checks/plan.md#identify-executed-inputs),
retaining the original execution snapshot and artifacts. Setting `e2e_head` alone
cannot establish that equivalence.
Follow-ups remain outside this batch's delivery scope. Three kinds of finding are
never follow-ups without a user decision: those introduced by the batch, those
sharing a root cause with selected work, and those narrowing a user decision (see
review workflow's review-to-coverage-completion section). The [overall-scope rules](scope.md)
decide whether dispatch queues them for a later batch under existing authorization.

Pass live ticket IDs and predecessor lists to run_control.research before cutting, claiming or accepting. For trackers refresh directly without a local ticket mirror.
Before phase changes, planning, worker registration, submission and acceptance, export a fresh
`ZLOOP_NATIVE_BOARD` from the tracker in that command’s environment.
For example, `{"board":"https://tracker.example/project","tickets":{"T-1":[],"T-2":["T-1"]}}`
binds the card URL and lists every ticket with its direct predecessors.
Discard the snapshot after each command. Include every split and external predecessor. Recheck the affected closure at launch. Keep independent ready work moving.

An empty tracker permits refine only before alignment maps the first ticket.
For a native tool call, read the tracker again after planning. Add `observed_at`
(Unix seconds with fractions at read time) and `attempts` (exact IDs in this
call, e.g. `["a/1","b/1"]`) to the snapshot JSON. Run
`python3 scripts/dispatch_state.py refresh --card "$card" --input "$snapshot"`
immediately before invoking the tool. The hook consumes this read once under
the card lock. It expires after 60 seconds or on replan. Refresh again for
each retry. The host's startup environment cannot authorize a native call.

For each worker registration, supply a new command-local `ZLOOP_NATIVE_BOARD`
to `worker_lifecycle.py record`. The launch read has already been consumed.
After all selections register, verify startup and arm the wake. Stop can then
yield without a tracker snapshot or a new plan.

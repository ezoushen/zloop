# Development

Changes to the plugin follow its own architecture rules
([writing-agent-docs](../.agents/skills/writing-agent-docs/SKILL.md)); the checks
below enforce them. Read the [decision index](adr/README.md) before an architectural change:
only accepted ADRs bind, and a change that conflicts with one is raised, not worked around.

- A new ADR's number is re-checked against the fetched `main` before review, and renumbered on a collision
  ([ADR 0001](adr/0001-adr-numbers-are-checked-on-main.md)).
- Grilling asks the user about principles and material forks only, never implementation detail
  ([ADR 0002](adr/0002-grilling-asks-principles-only.md)).
- An ADR records a decision others must follow, or one that passes the three tests; a bare rule goes to the rules
  file ([ADR 0003](adr/0003-adrs-record-what-others-follow.md)).
- An accepted ADR is superseded, never rewritten
  ([ADR 0004](adr/0004-adrs-are-superseded-never-rewritten.md)).
- The ADR index is updated in the same commit as the ADRs it lists
  ([ADR 0005](adr/0005-the-adr-index-is-the-current-state.md)).
- An ADR is accepted, superseded or deprecated, never proposed
  ([ADR 0006](adr/0006-adr-statuses-have-no-proposed.md)).
- Builders work test-first from `standards/tdd.md` and each test protects a named business rule
  ([ADR 0007](adr/0007-builders-work-test-first-from-our-own-standard.md)).
- Builders refactor the ticket's own code after green, within the ticket's scope
  ([ADR 0008](adr/0008-builders-refactor-after-green-within-the-ticket.md)).
- The plugin declares no external skill package as a dependency
  ([ADR 0009](adr/0009-the-framework-depends-on-no-external-skill-package.md)).
- Autopilot merges only with `--auto-merge`, through the repository's normal path
  ([ADR 0010](adr/0010-autopilot-merges-only-through-the-normal-path.md)).
- Docs that link the engineering standard add rules and never relax one of its principles
  ([ADR 0011](adr/0011-the-engineering-standard-is-extended-never-overridden.md)).
- An autopilot resume timer is the user's own take-over, authorized on the run card and run as `--take-over --timed`
  ([ADR 0012](adr/0012-an-autopilot-resume-timer-is-the-users-own-take-over.md)).
- Before a stable release a name, field, flag or saved-state format changes in one switch, with no alias, fallback,
  reader of the old form or migration ([ADR 0013](adr/0013-no-backward-compatibility-before-a-stable-release.md)).
- The doc checker reports an _Avoid_ phrase the glossary lists when an agent doc uses it, naming the term to write
  ([ADR 0014](adr/0014-the-doc-checker-enforces-the-glossary.md)).
- An effort level adds or removes only work beyond the engineering floor and the required checks, and a missing level
  is the default, never the one used last ([ADR 0015](adr/0015-effort-levels-scale-thoroughness-above-a-fixed-floor.md)).
- A worker counts only when its own session record shows its startup and a reply after its packet, and the stop hook
  holds a review until its configured reviewer is collected, a launched one failed, or no route exists ([ADR 0016](adr/0016-a-worker-counts-only-with-its-own-session-record.md)).
- A gap reachable through zloop's own commands is closed in the script that writes the worker record; a hand edit of a
  record gets no tamper check or reminder ([ADR 0017](adr/0017-zloop-does-not-police-hand-edits-of-its-worker-records.md)).
- A local ticket branch lands by rebase and fast-forward, and its done check compares each commit's change when
  the commit is no longer an ancestor ([ADR 0018](adr/0018-tickets-land-by-rebase-proven-by-patch-equivalence.md)).
- Ticket, commit and PR titles follow git's summary-line convention in standards/titles.md
  ([ADR 0019](adr/0019-titles-follow-gits-summary-line-convention.md)).
- Autopilot finishes one or two tickets with no pause-list action or material question without an interview or a
  confirmation, keeping the required checks and one review ([ADR 0020](adr/0020-small-work-finishes-without-an-interview.md)).
- OpenCode-runtime workers launch only through Herdr, each on a private `opencode serve` that shares the user's data
  folder for logins; the resolver refuses native-subagent routes ([ADR 0021](adr/0021-opencode-workers-run-through-herdr-on-a-private-server.md)).
- An OpenCode worker's server runs under a `scripts/seatbelt.py` profile, and its launch is refused where the sandbox
  cannot be proven enforced ([ADR 0022](adr/0022-opencode-workers-run-inside-an-os-sandbox.md)).
- Every worker transport follows the same framework rules and differs only in the means that carry a rule out;
  a difference stands only where a transport lacks the means, and the code says so
  ([ADR 0023](adr/0023-worker-transports-follow-the-same-framework-rules.md)).
- The control record owns the managed run card. When the Markdown is missing or matches the exact view an interrupted
  publication was replacing, readers use the control record. Other edits require reconciliation against the reviewed
  view hash, and reconciliation preserves the displaced bytes
  ([ADR 0024](adr/0024-the-control-record-owns-the-managed-run-card.md)).
- The user is reached only for context or authority an agent lacks. A reserved decision is assumable or grant-only, and
  `autopilot --assume` records assumptions instead of asking and delivers only a PR, with no merge grant
  ([ADR 0025](adr/0025-the-user-is-reached-for-context-or-authority.md)).
- The `--auto-merge` a user types with the autopilot command is the merge grant: zloop reads it from the bound host's
  conversation record, checks T3's origin where T3 can say, and merges through GitHub with the reviewed head pinned
  ([ADR 0026](adr/0026-the-typed-auto-merge-flag-is-the-merge-grant.md)).
- Without T3's credential a session proves human intent from its own record
  ([ADR 0027](adr/0027-a-session-record-proves-human-intent.md)).

## Suite and hooks

`python3 tests/run_all.py` runs every `tests/test_*.py` as per-class units with the plugin
`.venv` and exits 1 on failure. Runs share slots (`ZLOOP_TEST_SLOTS`, `ZLOOP_TEST_SLOT_DIR`).
The default is the minimum of eight, CPU count and any numeric cgroup v2 quota
(`/sys/fs/cgroup/cpu.max`, rounded up). Explicit slots must be positive integers.
Both runners accept named
`tests/test_*.py` scripts and reject other paths. The default suite needs
an installed `claude` for `test_claude_effort.py`, which runs it against a local fake
API. Collection and test units each get a private temporary directory and fresh home,
Codex and XDG directories. They start without host session IDs, Herdr and T3 variables.
Git discovery stops at the unit's private directory and finds fixture repositories
created within it. The runner refuses a temporary path inside a Git worktree,
including a symlink to one, and reports passed and failed script and unit counts.

During repairs run only affected scripts, e.g. `.venv/bin/python tests/run_clean.py tests/test_pre_push.py`.
Leave the full suite to pre-push. CI remains authoritative.

`run_clean.py` uses a clean environment
and a minimal PATH that keeps the caller's `git`, `claude` and `node` directories, in
caller order, ahead of the system paths. When macOS selects `/usr/bin/git`, the runner prepends a private directory
containing only a `git` symlink to the binary from `xcrun -f git`. For individually executed tests,
`tests/support.py` supplies temporary zloop state, configuration and Codex home and
provides fixtures with their own host IDs where needed.

`--shard K/N` (in `run_all.py` and `run_clean.py`) runs the K-th of N disjoint parts of the scheduled units, balanced by
test count, so N machines cover the suite once. A run ends with its ten slowest units and their wall seconds.
`run_clean.py --parity` uses the same slot budget. Python resolves only loopback hosts, and the run prints tool versions and refuses git older than 2.40.

Hosted CI (`.github/workflows/ci.yml`) runs once per change: `pull_request`, and `push` only for `main`; a newer push
cancels the older run. `fast` runs the whole-repository doc check and the workflow contract test. `suite` runs the
parity lane as 4 shards on `ubuntu-latest`; re-pick from the slowest units. `macos`
runs the parity lane on the scripts that branch on `darwin` or reach `sandbox-exec`, even indirectly; `tests/test_ci_workflow.py` lists them.
`minimum` installs dependencies and tests attestations on Python 3.9 and 3.10.
`ci-ok` passes only when all jobs succeed.

Enable the Git hooks once per clone with `git config core.hooksPath .githooks`:
- `pre-commit` (about a second) runs the doc checker on changed files and checks the
  syntax of staged Python and shell files. The doc check reads files as they are on
  disk, so unstaged edits and untracked docs count, not only what is staged. It also runs
  `.agents/skills/writing-agent-docs/check_comments.py`, which reports provenance labels in the comments of
  every file as the index holds it (what the commit records), other than Markdown and JSON (review rounds such as `Review (Codex):`, live runs, ledger rows, dates),
  read through the common comment markers: a comment states its rule
  and the history goes in the commit message ([code comments](../standards/code-comments.md)).
  `tests/test_comment_check.py` runs it on the whole repository, so a label committed past the hook stops the push
  and fails CI.
- `commit-msg` holds each commit header to the [titles standard](../standards/titles.md); a refusal names the
  broken rule.
- `pre-push` checks out each distinct pushed ref tip into a temporary worktree and runs the
  whole-repo doc check and the suite there, so the result is the pushed code's. Once 25 files changed since the
  last `audit/docs-*` tag it also prints that a [doc re-audit](doc-audit.md) is due; that notice never stops a push.
  It skips intermediate commits, unchanged refs and deletions. A new ref in a later push
  rechecks the tip without a reuse marker. An older commit without the checker
  or suite is pushed with a warning. The checks run in a session of their own, without
  a terminal: Ctrl-C or any signal to the hook reaches them once, as the same signal,
  followed by TERM after 2 s and KILL after 5 s, and the temporary worktree is
  removed. Not covered: a check that starts its own session (`setsid`), and `kill -9`
  of the hook, which leaves the checks running; the next push removes their worktree
  once they have finished.

In Claude Code, `.claude/settings.json` also runs the architecture part of the doc
checker after every Edit or Write.

## Native checks

The package and profile readers of the installed CLIs are opt-in and make no model
calls:

```sh
.venv/bin/python -B tests/test_router_profiles.py
.venv/bin/python -B -m unittest discover -s tests -t tests
# Installed CLI discovery, OpenCode 2 and Claude profile readers:
ZLOOP_NATIVE=1 .venv/bin/python -B tests/test_cross_host.py
ZLOOP_NATIVE=1 .venv/bin/python -B tests/test_agent_models.py
# Pi SDK discovery and bootstrap, isolated from user extensions:
ZLOOP_NATIVE_PI=1 .venv/bin/python -B tests/test_cross_host.py
```

They validate discovery, invocation metadata and registration. When this source is
installed in Claude, the check also verifies that the development plugin is enabled
and has no loading errors, including missing dependencies. Pi's isolated SDK check
also exercises bootstrap startup/reload. They do not launch workers or establish that
native hooks are trusted in a live session. Use native readers for shared skill
metadata: the generic skill-creator validator does not accept the Claude-specific
frontmatter this package uses.

**Still requires a live installed session in each host:** worker spawning and context
loading, review/fix/E2E, and interruption/resume. These are not claimed as passing.
Use the [review behavior rehearsal](rehearsals/review.md) for walkthrough discussion,
review handoff and finding adjudication, the
[dispatch recovery rehearsal](rehearsals/dispatch.md) for executor completion, failed
waits, state reconciliation and automatic review continuation, and the
[planning rehearsal](rehearsals/planning.md) for the alignment question filter.

The usage and spend reports and the local board's scheduler are in [tools](tools.md).

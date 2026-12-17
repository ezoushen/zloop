# Tools

Read-only reports and the local board's scheduler, for inspecting what a workstream cost or
what a local board would run next. The checks that gate a change are in
[development](development.md).

## Usage and spend tools

- The read-only [usage helper](../runtime/resources/claude-usage.md) ranks local Claude session families,
  includes native workers and attributes related worktree sessions over an explicit
  time window. It reports recorded tokens without estimating account credits.
- The read-only [workstream spend report](../runtime/workers/workstream-spend.md) divides a workstream's worker and
  orchestrator tokens by its accepted tickets and shows what the orchestrator's tokens
  went to. It reads Claude, Codex and Pi transcripts.
- `scripts/allowance.py status` reports the Claude Code and Codex allowance windows and
  their pressure levels; see [selection](../runtime/routing/choose.md#allowance).
- `scripts/outcomes.py summary [--agent <agent>] [--job <job>]` counts each
  candidate's accepted, failed and pending attempts across workstreams;
  `scripts/outcomes.py import <decisions.jsonl | workers.sqlite>...` adds past decision
  journals and lifecycle state files once.

## Local Markdown board

The scheduler runs from any directory and is not used for remote trackers:

```sh
python3 /path/to/zloop/scripts/next_tickets.py --repo /path/to/project feature-name --check
python3 /path/to/zloop/scripts/next_tickets.py --repo /path/to/project feature-name --lint
python3 /path/to/zloop/scripts/next_tickets.py --repo /path/to/project feature-name --max-live 3
python3 /path/to/zloop/scripts/next_tickets.py --repo /path/to/project feature-name --set feature-name/01 status=implementing --counts
```

`--lint` reads each acceptance criterion's `Verify (code|agent|user):` line without running it and prints one
line per criterion with no known observer or a code command that cannot signal failure (`true`, `echo`, or a
failing step followed by `|| true` or `; exit 0`, with or without backticks around it) and reports a finding only when the
last step able to fail is followed by steps that cannot, so `false || true && false` and `set -e; false; echo ok` pass. Unquoted text
counts as a command only for exact `true`, `:`, `exit 0` steps; shell it cannot read is left alone. It exits 0 when clean, 1 with findings and 2 for invalid
invocation; `--check` keeps its own exit codes.

Omit the slug for all workstreams. An unknown slug or argument fails. Scope controls
selection, board, counts and mutation; locks and validation still see other workstreams.
Use one orchestrator per checkout. Invoke the plugin's resource lock
(`scripts/resource_lock.py`) directly when a project needs it; never copy it into the
project.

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

`--lint` reads each criterion's `Verify (code|agent|user):` line without running it. It prints a finding for a missing
observer, a blank code verification or a command that can only succeed. It follows success and failure through
simple POSIX chains of `&&`, `||`, `;` and pipelines, including a single trailing semicolon. Quoted punctuation
and a literal `#` inside a word stay part of the argument. Both `false && true; exit 0;` and
`false && true || true` hide the failure.
Unquoted text recognizes only exact command steps such as `true`, `:` and `exit 0`. Shell options and complex
syntax fall outside the check. Exit codes are 0 when clean, 1 with findings and 2 for invalid invocation.
`--check` keeps its own exit codes.

Omit the slug for all workstreams. An unknown slug or argument fails. Scope controls
selection, board, counts and mutation; locks and validation still see other workstreams.
Use one orchestrator per checkout. Invoke the plugin's resource lock
(`scripts/resource_lock.py`) directly when a project needs it; never copy it into the
project.

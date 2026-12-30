# Orca environment guidance

Contents:
- [Route before launching](#route-before-launching)
- [Start each worker with orchestration](#start-each-worker-with-orchestration)
- [Wait and recover](#wait-and-recover)
- [Sandbox stance and session identity](#sandbox-stance-and-session-identity)
- [Retire a worker](#retire-a-worker)

Load alongside the current host adapter when an `orca` route is selected or when
`ORCA_TERMINAL_HANDLE` or `ORCA_AGENT_SESSION_ID` is present. Orca provides a
supervised worker transport (`orca orchestration`); the orchestrator keeps its own
host identity. Read the installed CLI's help (`orca orchestration worker-start --help`,
`orca orchestration send --help`, `orca orchestration worker-show --help`,
`orca orchestration worker-read --help`, `orca orchestration worker-release --help`)
before the first launch; it owns command syntax. This file owns zloop coordination.

## Route before launching

Use the configured route or the ambient Orca transport inside an Orca session
(`ORCA_TERMINAL_HANDLE` or `ORCA_AGENT_SESSION_ID`). On macOS, Orca Desktop installs
its CLI inside `Orca.app` and exports `ORCA_CLI_COMMAND` in sessions it starts; zloop
resolves `ORCA_CLI_COMMAND`, `orca` or `orca-ide` on `PATH`, or the macOS bundle path.

Preflight verifies `orca status --json` (`runtime.reachable` and `graph.state == "ready"`),
the target agent in `orca agent installed --json`, and any saved remote server in
`orca environment list --json`. Follow a refusal's named layer; never restart or
modify the user's Orca runtime to force a launch.

Pass the destination's host adapter to a cross-framework worker, plus this guide,
using absolute paths for the adapter, agent and job files.

## Start each worker with orchestration

1. Start each worker with the helper so managed runs record their launch claim, the
   resolved agent/model/effort and `--keep-open` are passed consistently, and bare CLI
   resolution works when `orca` is outside `PATH`:

   ```sh
   python3 <plugin_root>/scripts/transport_orca.py start \
     --route <resolved-execution.json> --worktree <worktree-path>
   ```

   Pass `--worktree-selector <selector>` only when targeting a remote paired environment
   whose workspace is not a local path. The helper runs `orca orchestration worker-start
   --keep-open --worktree path:<worktree>` with a fixed startup-only probe. Record the
   returned root `dispatchId`, and wait until `worker-show --dispatch <id> --json --full`
   reports `worker.state == "succeeded"` and `projection.stage.activity` is no longer working.
2. Register the worker through [worker attempts](../runtime/workers/prepare.md) with
   `runtime: "orca"`, `native_session: "<rootDispatchId>"`, and
   `orca: {"dispatch": "<rootDispatchId>"}` (plus `environment` when targeting a saved
   paired server). Registration refuses follow-up dispatch IDs (`followUpOf != null`),
   so one Orca conversation keeps one root identity across retries and independent jobs,
   and verifies that a local worker's workspace path matches the assigned `worktree`.
3. Capture the startup record JSON with:

   ```sh
   python3 <plugin_root>/scripts/transport_orca.py capture \
     --dispatch <rootDispatchId> --record <native-record.json>
   ```

   The lifecycle reads observed `provider`, `model`, and `effort` only from Orca's
   admitted runtime or effective/configured start options (never host-typed `requested`
   values).

## Wait and recover

Submit the registered productive packet with an absolute `--body-file <packet-path>`
and no `--delivery immediate` (default `queue` starts a follow-up dispatch on the
settled `--keep-open` worker):

```sh
orca orchestration send --to dispatch:<rootDispatchId> --subject '<assignment>' \
  --body-file <absolute-packet-path> --json
```

`worker_lifecycle.py submit` resolves `orca` via `ORCA_CLI_COMMAND`, `PATH`, or the
macOS app bundle, wraps the send through `transport_orca.py submit-send` to confirm the
follow-up `dispatchId` receipt, and seeds the initial transcript `worker-read` page and
cursor in the `native` record file so long turns (>40/50 messages) preserve the opening
packet. If seeding fails, `submit` still settles while writing a warning to the submit
receipt's `log` file; check that log and run `transport_orca.py capture` early
(repeating until `messages` is above 0) before 40 messages accumulate.
Acknowledge the submit receipt, record `reconciled`, then arm `watch` on
`python3 <plugin_root>/scripts/native_wait.py orca <rootDispatchId>`. The transport
follows `dispatch.followedBy` and `handedOnTo` to monitor the active follow-up dispatch.
`native_wait.py orca` exits 0 once the follow-up dispatch settles `succeeded` and goes
idle, and 1 when it fails, waits on a human prompt (`observation.agentWait` or
`attention`), or is released.

Instruct each Orca worker to conclude its turn after writing its zloop report by
calling `orca orchestration send --type worker_done --subject '<assignment>' --outcome succeeded --body '<summary>'`.
Before collection, refresh that same `native` record file using `transport_orca.py capture`:

```sh
python3 <plugin_root>/scripts/transport_orca.py capture \
  --dispatch <rootDispatchId> --record <native-record.json>
```

`capture` records the full `worker-show --full` lineage chain, pages `worker-read`
forward from the saved submit cursor so long transcripts keep the packet message, and
attaches `orca orchestration brief --dispatch <activeId> --json` (because `worker-read`
truncates long preamble-wrapped user messages). The lifecycle verifies the lineage back
to `<rootDispatchId>`.

After a timeout or failed wait, inspect `orca orchestration worker-show --dispatch <id> --json --full`
and lifecycle `status` before waiting again or resubmitting.

## Sandbox stance and session identity

Orca spawns the provider itself under its own host/project settings, so zloop cannot
wrap `launch.argv`, while local launches bind the assigned git worktree via
`--worktree path:<worktree>` and verify `worktreeId` at registration. Register the root
`dispatchId` as `native_session`; Orca's `worker-show --full`, cursor-paged
`worker-read`, and `brief` records prove settings, follow-up lineage, packet delivery,
and reply.

## Retire a worker

After accepting or deferring an owned worker's final result, retire it through the
[retirement contract](../runtime/resources/retire.md), supplying non-empty `evidence`
naming how the worker was reconciled. `retire` resolves the active follow-up dispatch
and runs `orca orchestration worker-release --dispatch <activeId> --json`, confirming
`released` or `already_released` (and refusing `busy`, `waiting`, or `release_unknown`).
Never release a worker the orchestrator does not own; unowned workers record release
and leave their worker open.

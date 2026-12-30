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

1. Start each worker with a fixed startup-only probe and `--keep-open`, so Orca does
   not auto-release the worker before zloop submits the productive packet:

   ```sh
   orca orchestration worker-start --keep-open --agent <agent> --model <model> \
     [--effort <level>] --worktree <selector> \
     --spec 'Startup probe: reply READY and call orca orchestration send --type worker_done --subject READY --outcome succeeded --body READY.' \
     --json
   ```

   Record the returned `dispatchId`. Wait until `worker-show --dispatch <id> --json --full`
   reports `worker.state == "succeeded"`.
2. Register the worker through [worker attempts](../runtime/workers/prepare.md) with
   `runtime: "orca"`, `native_session: "<dispatchId>"`, and `orca: {"dispatch": "<dispatchId>"}`
   (plus `environment` when targeting a saved paired server).
3. Save the combined startup record JSON (`{"show": <worker-show --json --full>, "read": <worker-read --json>}`)
   as the attempt's `native` record. The lifecycle reads `provider`, `model`, and
   `effort` from Orca's `worker.startOptions` (`runtime` admitted, then effective/configured).

## Wait and recover

Submit the registered productive packet with `--body-file <packet>` and no
`--delivery immediate` (default `queue` starts a follow-up dispatch on the settled
`--keep-open` worker):

```sh
orca orchestration send --to dispatch:<dispatchId> --subject '<assignment>' \
  --body-file <packet-path> --json
```

Acknowledge its receipt, record `reconciled`, then arm `watch` on
`python3 <plugin_root>/scripts/native_wait.py orca <dispatchId>`. The transport follows
`dispatch.followedBy` and `handedOnTo` to monitor the active follow-up dispatch.
`native_wait.py orca` exits 0 once the follow-up dispatch settles `succeeded`, and 1
when it fails, waits on a human prompt (`observation.agentWait` or `attention`), or is
released.

Instruct each Orca worker to conclude its turn after writing its zloop report by
calling `orca orchestration send --type worker_done --subject '<assignment>' --outcome succeeded --body '<summary>'`.
Before collection, overwrite that same `native` record file with the active follow-up
dispatch's `worker-show --json --full`, `worker-read --json`, and
`orca orchestration brief --dispatch <activeId> --json` (under `"brief"`, because
`worker-read` truncates long preamble-wrapped user messages); the lifecycle verifies
`dispatch.followUpOf` against the registered `dispatchId`.

After a timeout or failed wait, inspect `orca orchestration worker-show --dispatch <id> --json --full`
and lifecycle `status` before waiting again or resubmitting.

## Sandbox stance and session identity

Orca spawns the provider itself under its own host/project settings, so zloop cannot
wrap `launch.argv` or bind an arbitrary external worktree path: verify the assigned
worktree identity from the worker's report, and follow Orca's workspace settings.
Register the initial `dispatchId` as `native_session`; Orca's `worker-show --full`
and `worker-read` records prove settings, follow-up lineage, packet delivery, and reply.

## Retire a worker

After accepting or deferring an owned worker's final result, retire it through the
[retirement contract](../runtime/resources/retire.md). `retire` resolves the active
follow-up dispatch and runs `orca orchestration worker-release --dispatch <activeId> --json`,
confirming `released` or `already_released` (and refusing `busy`, `waiting`, or
`release_unknown`). Never release a worker the orchestrator does not own; unowned
workers record release and leave their worker open.

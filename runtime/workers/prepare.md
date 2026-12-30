# Prepare a worker attempt

Use this protocol for delegated work, review included, and on resume or compaction.
The orchestrator owns its state; workers return evidence through their
assigned channel. Keep one absolute `workers.sqlite` path per orchestration run in
the main checkout's retained reports directory, `.scratch/<slug>/reports/workers.sqlite`;
the yield hooks read only that location. Use the maintained
`scripts/worker_lifecycle.py`; do not copy it into the project. Read-only workers
only return evidence. If the orchestrator itself cannot write
coordination state, preserve the gap and use supported native waits and reports.

The hooks log supported `herdr agent start` commands to `.scratch/herdr-launches.jsonl` in the main
checkout. Text containing `HERDR_SOCKET` logs the launch with no server field or cwd;
a registration or dismissal naming that agent or pane on any server accounts for it. A logged launch no attempt
accounts for holds the stop even after its pane closed; the stop message names it and the command that dismisses it
(`hooks/herdr_launch.py dismiss`, with the reason it requires), as [wait](wait.md) says.

Launch every worker with `ZLOOP_WORKER=<slug>/<assignment>` in its environment (in
Herdr, the Herdr guide's tab recipe sets it). For the Herdr
checks a session is a worker exactly when this marker is set: the stop check still holds it
for its own launches, but not for live agents beside it. A session without it is a
orchestrator, wherever it runs and whichever pane it is in.

The helper records attempts and durable receipts. Its `submit` captures
session-bound native settings before invoking a productive prompt command. It
neither launches workers, parses assignment output nor approves a design.
Its wait can deliver durable receipts through a declared native parent callback;
it cannot wake a sleeping host. `collect` requires retirement or explicit retention; `retire`
closes a Herdr worker's pane through Herdr's native lifecycle interface and confirms it absent,
takes a T3 worker's archived thread, or releases an Orca worker through `worker-release`.
Native tools own those operations. Their callbacks are useful delivery signals;
the retained state remains the collection source after a callback or context is lost.
The wait wrapper needs a POSIX host with `ps` and process-group controls; without
them use the native wait/collection path.

After preparing an attempt, [wait](wait.md), [collect](collect.md) and [retire](../resources/retire.md).

1. Resolve settings from the **calling** host and save the resolver JSON. A Pi
   orchestrator remains `--host pi` when its selected destination is Codex.
   Map the resolved controls to the installed executor's actual model and effort
   controls. A model name or “think hard” in the prompt cannot set them.
2. Create a fresh worker/conversation for a new ticket or agent. Obtain its native
   session identity as well as the transport handle. A fresh pane or a worker's
   claim of fresh context does not establish a new conversation. Give each worker a
   tab or window of its own, as the host's guidance describes, never a split of the
   orchestrator's. Register before submitting productive work, using the following
   input shape:

   ```json
   {
     "kind": "register", "attempt": "ticket-12/implementation-1",
     "assignment": "ticket-12", "repo": "/absolute/main-checkout",
     "worktree": "/absolute/ticket-worktree", "head": "pinned-input-revision",
     "execution": "/absolute/reports/resolved-execution.json", "runtime": "claude",
     "worker": "returned-transport-handle", "native_session": "native-conversation-id",
     "owned": true, "packet": "/absolute/reports/ticket-12-assignment.txt"
   }
   ```

   Pass the event file with `record --state /absolute/reports/workers.sqlite
   --input /absolute/register.json`; registration takes only the fields named here (plus `native`, a Pi child's
   session record). Assignment IDs identify a ticket and bounded
   job scope; attempt IDs identify retries. The execution snapshot must carry
   `agent` and `job`, and supplies the requested settings. `packet` is the exact
   assignment text sent to the worker. Inspect its required inputs and permissions with
   `agent_defs.py --job <job>`; name inputs as `name: value`. A repair's `findings:`
   names IDs the repair plan already holds when the worker starts: collecting a completed review under `--autofix`
   plans its confirmed ones marked `comment`, and `plan --job repair --finding <ID>` adds any other one cleared for
   repair. A repair of a collected attempt's work adds `repairs`, naming that attempt; a third repair in a chain also
   adds `premise`, a sentence naming the earlier fixes' shared assumption and why it is being changed. When
   `wake-triage` is enabled, add `journal`, the absolute session decisions journal. A worker started through Herdr adds
   `"herdr": {"session": "<herdr session>"}` (`herdr session list` names it), with its agent name or pane as
   `worker`; registration reads its pane, tab,
   workspace and name from Herdr and refuses what Herdr contradicts, or a tab the worker shares
   or the orchestrator's. Herdr registration submits its own bounded startup probe and
   waits for Herdr's session identity, which fills `native_session`: Herdr's ID, or the session its record path
   names once the probe has written it.
   A worker started through T3 Code registers with `"runtime": "t3"`, adds `"t3": {"thread": "<thread id>"}`,
   naming the thread T3 reports, and gives that thread id as `native_session`; registration confirms the thread
   with T3 (its CLI, or a linked environment's MCP server). hosts/t3.md names the rest of the T3 flow.
   A worker started through Orca registers with `"runtime": "orca"`, adds `"orca": {"dispatch": "<root dispatch id>"}`
   (plus `"environment"` for a paired remote server), and gives that root dispatch ID as `native_session`;
   registration confirms the settled root dispatch and local worktree path with Orca. hosts/orca.md names the rest
   of the Orca flow.

   An owned worker on a direct local Bash route with a backend slot may add
   `"local_owner": {"pid": 123, "stamp": "<start stamp>"}`. The launcher supplies the PID
   of the actual worker from its local launch and the trimmed output of
   `LC_ALL=C TZ=UTC ps -p <pid> -o lstart=`. Supply this evidence only when the process's
   lifetime bounds the work. A wrapper that can leave work running, the registration
   CLI, and a watch provide no such evidence. Registration records the owner only
   when its local start stamp matches. Native children, Herdr, T3, Orca and other routes
   without this proof keep their slots until collection, closure or state removal.

   When the snapshot applied a decision-model recommendation, the helper records
   that decision for you: its action at registration, its execution at verified
   startup and its outcome at collection. A `journal` field in a `record` or
   `collect` result reports a capture gap; without that field nothing was linked,
   so record an override yourself. An unbound forwarding executor needs an explicitly verified
   destination; a known destination must agree with the resolver.
3. Name the attempt (`attempt: <attempt>`) in a packet the worker gets before registration (a native child,
   a T3 thread, an Orca worker, another skill route); registration adds that line to a Herdr worker's packet, so submit the file as
   registration leaves it. Collection needs its worker's reply;
   Codex native children prove parentage through rollout metadata.
   Use `submit` for transport commands. Native children use `worker_lifecycle.py record
   --state ... --input /absolute/startup.json` with `kind: startup`, `attempt` and
   `native`: the record path named by the host adapter. Optional `model_alias_evidence`
   names an installed binding. Pass `native` again to `collect`; refresh an OpenCode export.

   **Startup order.** Start the worker, then register with the assignment as `packet` and `submit` it.
   Herdr registration owns its startup probe; other executors obtain the session ID first
   (probe for a fixed reply and no tools if needed).
   A native child already has its assignment; record its startup once its record is available.
   A native child's record may name another directory; startup and result checks do not check its worktree
   from that directory. Collection checks its writes in the assigned worktree; for a read-only Pi child,
   it also checks any other checkout named by its startup record against that checkout's startup baseline.
4. For supported native formats, invoke productive work through `submit --state
   ... --attempt ... --input /absolute/submit.json`, using this input shape:

   ```json
   {
     "native": "/absolute/native-session-evidence",
     "argv": ["herdr", "agent", "prompt", "worker", "assignment", "--wait",
              "--until", "working", "--until", "blocked", "--timeout", "45000"],
     "timeout": 60
   }
   ```

   `notify.argv` is any literal argv with one whole `{receipt}` argument. With no named parent agent
   (an unnamed orchestrator pane, or a subagent whose prompt would reach the user's
   session), use a command that only records the receipt, such as `["echo", "{receipt}"]`;
   it wakes nobody, so read the receipt with `status`.

   `native` is the registered session's Claude/Pi JSONL, Codex rollout JSONL, or
   a current OpenCode export JSON file (`opencode session export <native session>` in OpenCode 2,
   `opencode export` in OpenCode 1). Obtain it from the installed native
   interface. The helper retains settings and the source path without copying conversation contents.
   Verify source provenance and exclusive ownership of native controls; refresh an
   OpenCode export before submission. A source snapshot cannot intercept subsequent
   manual changes or an in-memory Pi branch switch that has not been persisted.

   Optional `model_alias_evidence` carries explicit host-verified installed binding
   references. It affects only model identity; effort must still match. The helper
   does not authenticate the semantic truth of these host assertions.
   The submit `argv` returns once the worker shows activity, as Herdr's
   `--wait --until working` and a `t3 thread send` with no `--wait` do. Exit 0 records `submitted` with the wait log as evidence;
   reconcile it, then wait for completion with `watch`. Any other exit leaves
   the attempt unsubmitted: inspect the worker and record `submitted` only with
   evidence of activity. Reconciliation never authorizes resubmitting the
   same attempt; inspect the native worker and use `watch` for continued monitoring.
   Further same-assignment work requires a collected, retained previous attempt.

   For native children, check `gate --state ... --attempt ... --stage work`
   before productive continuation. Record `submitted` when the native interface
   confirms acceptance of a separate assignment prompt.
   After a stalled or uncertain submission, inspect the same worker before retrying.

Same-assignment repair or recheck may retain context only after collecting the old
result, acknowledging its receipts and recording `retain` with a reason and next
use. Register the new attempt and verify its settings again. A native session is never
reused across tickets, repositories or agents, nor for a job that must be independent of one it did.
Pass a compact handoff: accepted decisions, pinned base/head, worktree, source/test
entry points, applicable evidence, unresolved risks and next action. Cache savings
do not justify carrying an unrelated conversation into a review.

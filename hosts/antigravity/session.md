# Antigravity adapter

Antigravity loads the shared skills from the plugin root, and the `SessionStart` hook in the root's `hooks.json`
supplies the host line. `host=antigravity` in the user's command is the selection `bootstrap.md` falls back to when
the hook did not run.

Run review and autopilot from the root conversation. Pass `--host antigravity` and read
[workers.md](workers.md) before delegation. Follow native permissions. On denial, report the boundary
and stop that action.

The shell's `ANTIGRAVITY_CONVERSATION_ID` binds reviews, workers and run cards. The Stop hook checks
that conversation in the project's directory and continues a normal stop while the yield gate holds.
When the gate gives up, the hook continues once with that notice: tell the user, then stop. If it cannot save its
count, pending gaps keep holding until the storage is writable; with none, it says so once a turn.
If the ID is missing, start a fresh Antigravity session with the plugin enabled.

For [run controls](../../runtime/workers/control.md#verify-human-intent), use the current conversation's
full record wherever the procedure asks for native proof, including the intent probe:

```sh
--runtime antigravity --native "$ANTIGRAVITY_APP_DATA_DIR/brain/$ANTIGRAVITY_CONVERSATION_ID/.system_generated/logs/transcript_full.jsonl"
```

Use the user's exact reply. For pause and take-over, ask for plain `autopilot --pause` or
`autopilot --take-over` if skill expansion obscures the typed command.

Only the standalone CLI has that proof. T3 records agents' and its own messages as the user's, some unmarked,
so where it hosts the session native proof is refused. Confirm and take over with
`--authorize` (**Relayed** there). Asked to pause, stop and record `end <card> --terminal waiting-on-user`
with the request as source; continue only when asked.

A T3 thread and an Antigravity conversation have separate IDs. Never supply one in place of the other.

## Resume timer

For an allowance pause, use a one-shot native schedule if the session offers one. Record its handle
and reset time on the card. Where scheduling is unavailable, report the earliest resume time and
`autopilot --take-over`. Install no operating-system timer.

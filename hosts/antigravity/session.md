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

For [run controls](../../runtime/workers/control.md#verify-human-intent), run `autopilot_card.py intent-probe`
first. Under T3 with `T3_ACP_MCP_ENDPOINT` and `T3_ACP_MCP_AUTHORIZATION`, T3 proves confirm, take-over and
`run_control.py resume` directly (omit `--native` and `--runtime`).

Only the standalone CLI has native proof:

```sh
--runtime antigravity --native "$ANTIGRAVITY_APP_DATA_DIR/brain/$ANTIGRAVITY_CONVERSATION_ID/.system_generated/logs/transcript_full.jsonl"
```

Use the user's exact reply (plain `autopilot --pause` or `autopilot --take-over` if skill expansion obscures it).
Client-hosted records mix in agents' messages unmarked, so native proof is refused there; without T3's credential,
use `--authorize` (**Relayed**). For a client-hosted pause, pass the user's words to `run_control.py pause --source`.

A T3 thread and an Antigravity conversation have separate IDs. Never supply one in place of the other.

## Resume timer

For an allowance pause, use a one-shot native schedule if the session offers one. Record its handle
and reset time on the card. Where scheduling is unavailable, report the earliest resume time and
`autopilot --take-over`. Install no operating-system timer.

# Antigravity workers

Antigravity orchestrates through [T3 Code](../t3.md) only. Resolve each [assignment](../../runtime/workers/launch.md)
with `--host antigravity`, including the reviewer and any repair or verification worker. Use the
configured T3 transport or direct provider binding even inside Herdr. The shared agents declare Claude
tools, so do not launch them as native Antigravity subagents.

Follow the T3 guide for startup, registration, waits and collection. Inside T3, use `delegate_task` for a
local child. Register the worker with `runtime: "t3"` and its own thread ID. Keep the orchestrator's
conversation ID in the shell. If no T3 route is reachable, report the failed check and the affected job.
Do not change hosts or review your own work.

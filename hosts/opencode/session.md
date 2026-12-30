# OpenCode settings adapter

There is no zloop OpenCode bootstrap extension. The plugin `plugin.js` supplies
`zloop host: opencode` and the absolute plugin root to every session's model calls, as the other
hosts' session hooks do, so the skills read their bootstrap and this file by those paths:
OpenCode's read tool does not follow a skill's `../../` through the symlinked install.
`host=opencode` in the user's command is the selection `bootstrap.md` falls back to when the
plugin is not loaded. Load shared skills through OpenCode's native skill discovery and preserve their
explicit invocation policy.

The plugin also runs the yield gate, logs each `herdr agent start` and, in a managed run, claims or refuses each T3
worker launch before it runs. OpenCode
cannot refuse a stop, so when a root session's turn succeeds with a gap, the plugin prompts
that session with the hold's message while the gate holds (it bounds the repeats of the same gaps, except required ones such as an owned run with no recorded end, which hold until cleared). When the gate gives up after three holds, it sends its notice once as a last prompt (the prompt call has no `noReply`), and the turn that starts is not held. Child sessions, one-shot
`opencode run` sessions and workers on Herdr's private server are not held; a child
session's launches count as its root session's.

Before configuring, launching or acting as a worker, also read [workers.md](workers.md). In
worker messages, `adapter` is this file's absolute path.

## Resume timer

OpenCode has no built-in scheduler, so an autopilot allowance pause can set no timer here. Put the
resume command, as the user types it in OpenCode, and the time after which it can run in the report, and install no
operating-system timer unless the user asks.

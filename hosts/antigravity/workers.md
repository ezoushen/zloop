# Antigravity workers

Antigravity launches no zloop worker. The resolver and the run card accept no `antigravity` host, and
Antigravity skips the shared agents, whose `tools` is written for Claude. Rewriting that field as the list Antigravity
asks for does not help: it then loads each agent and refuses to start it, because it knows none of Claude's tool names.

When a phase needs a worker, stop before it and name the command to run in Claude Code, Codex, Pi or OpenCode. Do not
pass another host's name to a script, and do not stand in for a worker or an independent reviewer with Antigravity's own
subagents.

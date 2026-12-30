---
name: setup
description: "Explain the current zloop setup, or inspect, configure or reset worker models, routes, pools, routers, profiles, thinking bounds and decision opt-ins and calibration at user, project or session scope."
disable-model-invocation: true
argument-hint: "[<question> | show|set|reset [agent|job|router|decisions|profile|model-definition|transport-definition] | calibrate | calibration status | check | retro <journal> | replay <journal> <cases>] [--scope user|project|session] [--config-profile <name>] [host=claude|codex|pi|opencode|antigravity] [--candidate <id>] [thinking=<label|JSON>]"
---

# setup

Contents:
- [Direct changes](#direct-changes)
- [Select the configuration flow](#select-the-configuration-flow)
- [Inspect effective settings](#inspect-effective-settings)

First read: the runtime bootstrap (`../../bootstrap.md`), the host session part.

The configuration procedure for the user-invoked setup command. The entry point first
reads runtime bootstrap and the active host adapter. No arguments means read-only
inspection, presented as the [setup tour](tour.md); so does a question or a request to
understand the setup. A direct request handles inspection, edits, resets and
validation through [select the configuration flow](#select-the-configuration-flow),
and a one-run choice is not a saved default.
Respect native invocation restrictions; a refused operation stays refused.
This file selects the flow and inspects settings. For edits read
[apply requested changes](apply.md); for resets and the final check read
[reset and validate](reset-and-validate.md). Decision calibration, retrospectives and
replays (`calibrate`, `calibration status`, `retro`, `replay`, `check`) follow the
[decision workflow](../../runtime/decisions/decision.md).
A direct, fully specified change needs no tour or repeated approval. Apply existing
authorization and report its effective result.

Two requests follow the [refresh-executors procedure](../refresh-executors/SKILL.md)
rather than the tour or the configuration flow. One is `/zloop:setup` with no arguments
while neither `~/.config/zloop/executors.json` nor `<project>/.zloop/executors.json`
exists: that is the first-time wizard. The other is a request to set up or change which
executors and models the configuration lists, rather than naming a field to `set` or
`reset`. A subcommand, a `--scope session` override or a question keeps its own path,
configured or not. Its script, `scripts/refresh_executors.py`, is the validator every
user or project write here goes through.

## Direct changes

Use `/zloop:setup` in Claude Code, `$zloop:setup` in Codex, or
`/skill:setup` in Pi. These are chat invocations, not shell commands. A request that
names `show`, `set` or `reset` goes straight to
[select the configuration flow](#select-the-configuration-flow) without the tour.
For example, using Claude's spelling:

```text
/zloop:setup set reviewer null
/zloop:setup set gemini-hydrogen roles=builder,reviewer thinking={"default":"medium","allowed":["medium","high"]}
/zloop:setup show reviewer
/zloop:setup reset model-definition gemini-hydrogen thinking
```

The first command masks lower-scope config for `reviewer` and restores native
defaults; the second assigns roles and bounded thinking on a model definition (labels
are checked against the destination before launch, not assumed portable across runtimes).

You can describe the same changes in natural language after the command. Name the
agent, desired executor and any model/thinking choices. Available agents are
`builder`, `reviewer`, `verifier` and `researcher`. The skill
uses the current host and project by default and asks only for missing choices
that cannot be established from the request or current setup.

Add `--scope user` for personal defaults or `--scope session` for a temporary
override; otherwise changes are project-local.
Explicit configuration requests authorize preparation of the plugin's isolated
validator environment if needed. Showing settings never installs dependencies or
starts a worker. After a change, the skill reports the saved path, effective
executor/model policy and any runtime checks still pending. Use the next ordinary
`dispatch` or `review` invocation to execute work; saving config does not run it.

## Select the configuration flow

For configuration requests, use `models`, `transports`, `agents`, `jobs`, `profiles`,
and `router` in `executors.json`. Read
[configuration examples](../../runtime/config/executors.md) and only the relevant
transport or adapter guide. The optional `host=` argument specifies the calling host
for inspection or host-scoped transport setup; if omitted, use the current host and
never infer it from a model name. It does not change the main session or supply tools.
Use [host selection](../../runtime/workers/launch.md#host-selection) to distinguish the
caller from the worker runtime. A named-profile request uses flat
`profiles.<name>.<agentOrJob>.candidate/thinking`; there is no `agents`, `choices`, or
`<worker-runtime>` wrapper. Preserve omitted fields. Profiles never replace pools or
transports. `--config-profile` explicitly selects a profile router; host or Herdr
names do not automatically select profiles.
For reusable models, read [model definitions](../../runtime/config/catalog.md).
Store descriptions, shared `thinking`, and optional `roles` under `models.<name>`, and
place host-runtime or direct T3/Orca entries in its ordered `bindings` array. Top-level
`transports.<runtime>` owns ordered launch transports (`subagent`, `herdr`, `t3`, `orca`). For
caller-specific delegates, use
[caller-specific routes](../../runtime/config/catalog.md#caller-specific-routes).
Update only the requested transport or binding and preserve sibling entries when saving.
Use `subagent` transports for same-runtime work (including Pi; OpenCode workers use `herdr` only, never `subagent`, `t3`, or `orca`), named `subagent`
entries with `callers` or `herdr`/`t3`/`orca` transports for cross-runtime work, or direct T3/Orca
bindings for provider models. Herdr transports require a real managed environment.
Provider connections stay in the host runtime, T3, or Orca. Keep agent pools shared;
preserve selection policy when changing only transport.

## Inspect effective settings

For a full inspection (**show**, or a request to see every setting), show the host,
router and selected profile/source, then each agent's and job's pool or single-model
pin, settings, and source.
Include shared decision backend, enabled families and offline calibration status;
`decisions.py status` reports saved warnings without inference or state writes.
Include a pool's candidates and descriptions, bounded `thinking` (`default` and
`allowed`), derived `roles`, and active session ID/path/source when present.
Show bindings, model IDs, definition sources, launch transports, direct T3 providers,
and excluded candidates with reasons.
`--list-candidates` permits inspection even when no candidate has a matching transport.
Report `selection_required` as an undecided assignment, not a selected model.
Show sparse flat profile overrides separately from the resolved pool.
Note native defaults only where no agent/job pool or `null` mask configures one. A
named bridge's destination may be unresolved; show that honestly. Read-only inspection
never creates files, installs dependencies, loads bridge agents, or starts workers.
Requested settings are not runtime proof.

# Configuring workers

No configuration is required for the existing native workflow. To choose how a
worker runs, its model, or its thinking level, use the **setup** command in chat
(`/zloop:setup` in Claude and Pi, `$zloop:setup` in Codex, `@setup` in OpenCode,
or the `setup` skill in Antigravity).
With no arguments or a question it takes the [tour](../skills/setup/tour.md):
available workers, launch routes, selection policy, decision opt-ins and which scope
supplies each effective value. A tour is read-only and never starts a router or
worker. Requested changes continue in the same conversation, at user, project or
session scope, with a focused diff and effective result. When you already know the
setting, name it directly (`show`, `set`, `reset`); the same command skips the tour.

```text
/zloop:setup
/zloop:setup Why does this project use a different router from my user default?
/zloop:setup Disable recovery decisions for this session only.
/zloop:setup set transports.codex to native subagent and configure reviewer model sol
/zloop:setup show reviewer
/zloop:setup Add role reviewer to model gemini-hydrogen and remove it from builder.
/zloop:setup Reset only the reviewer's thinking override; keep its model binding.
```

`/zloop:setup` updates or inspects `executors.json` (or session overrides). The first
`set` above configures the model catalog, role pools, or transports; leaving an agent
or job unconfigured (or set to `null` in a higher scope) preserves native defaults.
The command prepares the isolated validator environment when needed, validates the
configuration and reports where it was saved. Names and model controls must exist in
the target runtime or T3 provider; validation does not prove that a live delegate can run.

## Detect what this machine can run

`/zloop:refresh-executors` checks the installed claude, codex, pi and opencode CLIs, T3's providers (from a
T3-hosted session), local backends and Herdr, and reports each model as available, unavailable or unknown with its
evidence. It changes nothing it checks. With no `executors.json` it drafts a starter from what it found and proposes
roles from the providers' documentation; later runs apply renamed model ids and ask about every other change. It
writes `~/.config/zloop/executors.json` (user scope) unless `<project>/.zloop/executors.json` exists, which it
writes instead; `--scope user|project` chooses either. Each write shows its diff first, and none happens while a
managed run of the project depends on the file. `/zloop:setup` with no arguments starts the same wizard when no
configuration exists. Detection is advisory: a model that stops answering keeps its pins.

## Scope, models and pools

For `/zloop:setup` edits, project scope is the default. Add `--scope user` for personal
defaults shared across projects, or `--scope session` for temporary overrides that survive
resume. Changing models never changes the main session.

Define each model once under `models` with a task-fit `description`, ordered
`bindings`, optional shared bounded `thinking` (`{"default":"medium","allowed":["medium","high"]}`),
and optional `roles`. Each host-runtime binding declares `runtime` (`claude`, `codex`,
`pi`, or `opencode`) and its registered `id` (routed through `transports.<runtime>`),
while direct T3 bindings declare `transport: "t3"`, `provider`, and `id` (and direct
Orca bindings declare `transport: "orca"`, `agent`, and `id`). Individual
bindings inherit the model's `thinking`, override it, or set `"thinking": null` to
keep runtime defaults. Models listing an agent or job in `roles` automatically build its
pool unless overridden under `agents.<agent>` or `jobs.<job>` with explicit `candidates`,
a single `model` pin, or `null` (restore native defaults).

When credits or a provider are unavailable, a suitable remaining pool candidate is chosen
automatically, preserving user pins, scope and permissions; exhausted pools report
the blocker. Pools can opt out with `fallback:false`. All hosts apply the shared
resolver's model/thinking settings and keep native defaults for omitted fields;
workload labels do not select models.

Configuration lives in `.zloop/executors.json` or
`~/.config/zloop/executors.json`; its schemas ship with this plugin. See
[host selection](../runtime/workers/launch.md#host-selection) for precedence, the
[configuration guide](../runtime/config/executors.md) for examples and
manual setup, and [reset and troubleshooting](../runtime/config/troubleshooting.md).

## Transports

- **Sub-agent (`subagent`):** the host's native worker or an installed named delegate
  (with optional `callers` to bridge from another host; Pi uses pi-subagents).
- **Herdr (`herdr`):** built-in transport inside a Herdr session (`HERDR_ENV=1`).
  Configure [caller-specific routes](../runtime/config/catalog.md#caller-specific-routes)
  under `transports.<runtime>` to prefer native sub-agents for same-runtime work while
  keeping Herdr for cross-runtime workers; the [Herdr guidance](../hosts/herdr.md) covers
  waits and cleanup.
- **T3 Code (`t3`):** starts each worker in its own T3 thread via `transports.<runtime>`
  entries or direct `transport: "t3"` model bindings.
- **Orca (`orca`):** starts supervised workers through `orca orchestration` via
  `transports.<runtime>` entries, direct `transport: "orca"` bindings, or ambiently
  inside an Orca session (`ORCA_TERMINAL_HANDLE` or `ORCA_AGENT_SESSION_ID`); see the
  [Orca guidance](../hosts/orca.md).

The resolver refuses native OpenCode dispatch; OpenCode workers use the
[Herdr top-level route](../hosts/opencode/workers.md#top-level-workers), each inside an OS sandbox, so only on macOS
([ADR 0022](adr/0022-opencode-workers-run-inside-an-os-sandbox.md)).

## Routers and decisions

An agent can define a pool of allowed candidates (explicitly or via `models.<name>.roles`).
The `router` chooses through host judgment (the default), a skill, a built-in
decision-model client, or a flat named profile. Profiles use
`profiles.<name>.<agentOrJob>.candidate/thinking`; omitted fields leave
selection unchanged ([routers and sparse profiles](../runtime/config/routers.md#routers-and-sparse-profiles)).
Select one with `router: {"type":"profile","profile":"balanced"}`,
`--config-profile <name>` or `ZLOOP_PROFILE`. With no router configured, the
host chooses by [model routing](../runtime/routing/model-routing.md) in its
existing context (`router: {"type":"host"}`), without a separate model call.

For a local Jev/OpenJev service, configure its endpoint and model ID under
`decisions.backend`, enable `worker-selection`, and select
`router: {"type":"decision-model"}`. The
[decision-model router](../runtime/routing/decision-model.md) selects a permitted
model/effort pair and falls back to host judgment if unavailable or undecided. The
[shared decision loop](../runtime/decisions/phases.md) uses the same backend for
recovery and skill selection; enable only the families
you want. The [decision journal](../runtime/decisions/journal.md) retains prompts,
responses, actions, worker settings and outcomes. `/zloop:setup calibrate`
runs a labeled calibration, `retro <journal>` an offline retrospective and
`replay <journal> <cases>` a bounded wording/order experiment; replay does not train
a model. Synthetic examples are integration checks, not evidence of production
accuracy. Checkpoints accept [bounded image evidence](../runtime/decisions/images.md)
for visual choices.

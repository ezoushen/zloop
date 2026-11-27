# Apply requested changes

For **set** or a natural-language setup request, identify the target section:
`models.<name>`, `transports.<runtime>`, `agents.<agent>`, `jobs.<job>`, `router`,
`decisions`, or `profiles.<name>`. For a model with multiple bindings, establish the
intended binding (`runtime=<host>` or `provider=<t3-provider>`) before changing its
`id`, `thinking`, or `thinking_option`; accept `model=<id>` as an alias for `id=<model-id>`.
Transports (`transports.<runtime>`) are shared ordered launch lists (`subagent`, `herdr`,
`t3`); flat profiles change only `candidate` and `thinking` per agent or job. Use
project scope unless user or session scope is requested. Masking an agent or job with
`null` clears overrides and restores native worker defaults. Accept natural-language
setup requests and structured JSON; ask only if the target or goal is missing. Do not
invent command paths, agent names, providers, or models. Merely naming a transport or
delegate is not permission to install plugins or run a validation job.

For model definitions, role pools, bounded thinking, or **--scope session**, read
[models and transports](../../runtime/config/catalog.md) and
[session scope](../../runtime/config/session.md). Accept explicit `candidates` pools,
`roles` membership on models, or single-model pins (`{"model": "..."}`). Catalog
membership alone does not force every agent to use a model; assign `roles` or list it in
the agent's/job's pool. For agent grading, research the exact model and runtime, choose
candidates by the agent's obligations, and put conditional task limits in `description`.
Keep dated comparisons in research journals; use
[assignment selection](../../runtime/routing/choose.md) to filter each task. Pools have
no model default; `--candidate <id>` identifies the candidate to edit or pin.
For a per-candidate change, preserve sibling candidates and never silently collapse a pool
to one model. Shared `models` and `transports` edits affect every referencing agent and
job; update any referencing profiles or pools when removing a model definition. Pools
default to automatic availability fallback; set `fallback: false` only when requested.
`thinking=<JSON>` accepts `{"default": "<label>", "allowed": [...]}` on the model or
per binding (or `"thinking": null` on a binding to keep runtime defaults); a single
allowed value locks thinking.

Session edits use the stable root session ID from the assignment/environment or
existing workstream record. If unavailable, generate and retain one before the first
override. Use the resolver's `--session` for all affected inspections and descendants.
Copy the effective agent entry before a partial override, preserve unrelated session
entries, validate, and save the complete configuration through `--save-session`.
The saved file contains its repository/session identity plus `config`; the helper
input is only that `config` object. The orchestrator owns writes. Report the ID and
absolute path so resume can recover them. Never write session preferences to user
or project defaults, or treat another host's parent profile as the child's host.
Construct edits from layers up to the requested scope: user only for a user edit,
user plus project for a project edit, and those layers plus the matching session
for a session edit. Copy the affected effective object at that scope before a
partial override; never copy a higher layer's values into a lower file. Inspect
durable settings without `--session` and with `ZLOOP_SESSION` unset; for user
edits, read the user file directly rather than treating project resolution as user
defaults. Retain an active session's identity and show whether it still masks the
saved change. Explicit profile selection changes the view, not the saved router.

For a **router** request, store `{"type":"skill","skill":"<name>"}` with
optional user-specific `instruction`, `{"type":"profile","profile":"<name>"}`,
or `{"type":"decision-model"}` with the backend configured under
[`decisions`](../../runtime/config/decision-backend.md). For a decisions request, preserve
the effective object, then edit backend, enabled families or calibration as requested.
Enable only explicitly requested families. Record the registered endpoint/model and
known revision; absolute suite/baseline paths belong to the chosen config scope.
Calibration commands belong to the [decision workflow](../../runtime/decisions/decision.md);
configuration edits and inspection remain offline. `router: {"type": "decision-model"}`
uses `decisions.backend`. Removing `decisions` reveals the lower scope's object.
To disable backend decisions at this scope, preserve `decisions.backend` and set
`enabled: []`. Disable only a requested family by removing it from `enabled`.
Resetting `router` reveals the lower router, or host judgment when none remains.
To select host judgment over a lower router, save `{"type": "host"}`. Keep unrelated
decision families and calibration settings when changing only worker selection.
When no layer defines a router, choose by [model routing](../../runtime/routing/model-routing.md) in the host's current context.
External routing skills return selections; they do not execute assignments. Keep
other API protocols and credentials in that skill's integration. Decision-model
settings belong in `decisions.backend`, not the worker catalog. Preserve the existing router
when editing pools or transports. This command does not invoke a router or probe its
service; a requested integration test is separate from configuration inspection.

For a **profile** request, edit the flat `profiles.<name>.<agentOrJob>` entry. Omitted
fields leave selection unchanged. A `candidate` must belong to that agent's or job's
resolved pool and have a reachable binding; a `thinking`-only entry is checked against
the final selected model. Resetting a profile field removes that field; resetting an
agent/job entry removes only that entry and preserves sibling entries. Defining a
profile does not activate it unless requested; activation updates `router`.

`agents` entries, `jobs` entries, `router`, `decisions`, and named `profiles` replace
lower layers by key. Before a partial edit at a new scope, copy the effective object and
preserve unrelated entries. Report the edited profile and whether it is active.
Model bindings live in `models.<name>.bindings` (`runtime` + `id`, or `transport: "t3"` +
`provider` + `id`) and inherit `models.<name>.thinking` unless overridden or set to
`null`. `effort=<label>` remains a CLI input alias for `--thinking`. Check requested
controls against the actual installed destination's catalog when available and reject
known incompatible combinations. If the runtime cannot be inspected, save explicitly
requested, schema-valid settings and label their compatibility unverified; launch still
requires preflight. Never replace the user's model choice with a guessed supported
value. Follow the [automatic adjustment contract](../../runtime/workers/thinking.md)
for bounded `allowed` adaptation; reset thinking by removing `thinking` or setting it
to `null` on a binding.

An explicit configuration change includes preparing the isolated validator
environment when necessary: reuse the plugin .venv or an existing compatible
Python, and install requirements.txt there if missing. Follow the executor guide;
do not change global Python or account-wide host configuration. Read-only show
reports a missing dependency instead of installing it. Configuration changes do
not authorize live worker probes, third-party plugin installation or new credentials.

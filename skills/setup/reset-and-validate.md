# Reset and validate

## Reset only the requested settings

For **reset --scope session** without fields or a candidate, remove the named agent
entry to expose durable defaults, preserving unrelated entries. An explicit
whole-session reset uses `--reset-session`. Field/candidate resets use the instance
rules below. Within a pool, reset only the requested candidate's settings, preserving
its executor and siblings. Deleting a candidate requires an explicit request;
update any referencing profile entries in the same change.

For **reset** without session scope or a reset of one candidate's binding or
thinking settings, preserve sibling candidates and unrelated shared definitions.
Bindings require an `id`; setting `"thinking": null` on a binding clears thinking
overrides for that binding while keeping shared model `thinking` on sibling bindings.
Removing `agents.<agent>`, `jobs.<job>`, `models.<name>`, or `transports.<runtime>`
exposes lower scopes; setting `agents.<agent>` or `jobs.<job>` to `null` masks lower
scopes and restores native host behavior. Report which reset was applied and its
effective result. Do not silently drop user pins across scopes without reporting it.

## Validate and report

Write a user or project layer only through `python3 "<plugin_root>/scripts/refresh_executors.py" apply`, as
[validate and write](../refresh-executors/SKILL.md#validate-and-write) describes: the schema,
every agent, job and profile resolved from the hosts the user runs, the run guard, the diff,
then `--write` against the sha256 shown, with `--scope` naming the layer being edited.
A session override is validated by `--save-session`.
Inspect the result with `--list-candidates`, including every affected profile. Resolve
profile overrides with the relevant `--target-runtime` / `--target-provider` and
`--candidate` to check thinking.
A pending selection is valid and never authorizes a worker probe. Preserve unrelated
entries. Finish with the saved absolute path,
agent, transport/selection, model policy, model/thinking (or native defaults), and any
pending runtime checks. Show the focused diff without claiming a worker was tested.
New assignments read changes automatically; identify a reload only when native
profile discovery or plugin installation actually requires one.
Legacy layouts (`executor_types`, `runtimes`, bare-string `thinking`,
or nested profiles) fail schema validation with explicit errors, and a `models.json` file is not read; back up before
replacing them and never reinterpret malformed configuration as absent configuration.
Resolve references after merging user, project, and session layers; reject unknown
model or profile references cleanly.

A one-run request stays in the assignment, not a saved file.

For default native workers, prepare generated profiles only when requested controls
require them, preserving existing restrictions. Named sub-agents, Herdr, T3, and Orca
workers use their own supported controls; never replace a named delegate with a
zloop profile. Changes apply to new workers; do not restart live workers or
change the main model. Clean up only generated profiles proven unused by active or
resumable assignments. Report required reloads and unverified capabilities.

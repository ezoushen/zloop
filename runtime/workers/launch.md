# Launch a worker

Read before every worker launch. Goal: each worker starts on a verified executor with
resolved settings and a complete assignment.
Managed autopilot runs also follow [checked dispatch decisions](dispatch.md) before
launching: route receipts and a complete batch are runtime inputs, retained on resume.

Contents:
- [Host selection](#host-selection)
- [Resolution and models](#resolution-and-models)
- [Assignment and outcome](#assignment-and-outcome)
- [Fan-out](#fan-out)

Core owns assignments, scope, capacity, worktrees and acceptance gates. A transport
owns invocation: it starts the worker in the assigned worktree with the resolved
launch controls, leaves a native record the worker lifecycle reads, ends in the
lifecycle's wait and closes when retired; the lifecycle checks each step. Four
transports exist: native `subagent` (host child agent), built-in `herdr` (available
in supported `HERDR_ENV=1` sessions), built-in `t3` (T3 Code threads, preflighted
before launch), and built-in `orca` (Orca orchestration workers, available ambiently
inside Orca sessions or via explicit routes). Definitions are configuration data:
resolution never loads user-supplied code or custom schemas.

## Host selection

Claude, Codex and Antigravity startup hooks, Pi's bootstrap extension and OpenCode's plugin name the
current host. Without that hint, select the host explicitly under the runtime bootstrap.
Antigravity orchestrates through configured T3 routes only.

Model definitions under `models` declare `bindings`, optional bounded `thinking`, and
optional `roles` (agent or job names that automatically form default pools). Top-level
`agents` (`builder`, `reviewer`, `verifier`, `researcher`) and `jobs` can override
role-derived pools with explicit `candidates` pools, single `model` pins, or `null`
(masking lower layers to restore native defaults). `router` selects host judgment
(default), a routing skill, a System One decision model, or a flat named profile
([routers and sparse profiles](../config/routers.md#routers-and-sparse-profiles)).
Shared [decisions and calibration](../config/decision-backend.md) configure a backend
and explicit phase opt-ins; a decision-model router reads `decisions.backend`, while
skill and profile routers keep their own policy.

The routing profile is `--config-profile <name>`, else `ZLOOP_PROFILE`, else the
configured router; no router means host judgment. A profile name neither establishes
Herdr nor selects the host. Ordered `transports.<runtime>` entries pick the transport:
`subagent` wins for same-host work when listed before `herdr` or `orca` (or a caller-specific
`subagent` entry lists `callers`), while inside `HERDR_ENV=1` or an Orca session, `herdr`
or `orca` is available ambiently as a transport (and a configured native Claude route with
explicit effort switches to the active ambient transport so it can set reasoning
independently). Herdr routes need `HERDR_ENV=1` and runtime preflight; Orca routes
preflight the Orca runtime and target agent; direct `transport: "t3"` or
`transport: "orca"` model bindings resolve directly to that transport. One
flat profile (`profiles.<name>.<agentOrJob>`) works across transports without duplicating
pools. The separate `--profile` flag renders a native Claude worker settings file after
selection.

## Resolution and models

Before every worker launch, the orchestrator runs:

```sh
"<python>" "<plugin_root>/scripts/agent_models.py" --repo "<canonical-main-checkout>" --host <host> --job <job>
```

The job selects its agent. Supply `--job` for a launch route and `--agent <agent>`
for candidate inspection or settings edits. The assignment text
carries `adapter`, `agent_file`, `job_file`, `plugin_root`, `repo` and every input in the
job's frontmatter, each as `name: value`; registration refuses a `packet` missing one,
and on Claude the launch hook checks the prompt the same way. Use the plugin's
`.venv/bin/python` when present, else a Python with the required dependency if
configuration is present.

A `selection_required` result has no launch settings: finish
[selection](../routing/choose.md) first. Then read the returned `executor_guide` and the
active host adapter. Resolution never launches a worker. Only an explicit
`--assignment` (compact routing text) may call the decision backend and update
calibration monitoring. Only explicit session save or reset changes the session configuration.

Scope precedence is **session → project → user → native defaults**.
Model definitions, `transports`, `agents`, `jobs`, and `profiles` merge by name across
scopes (each higher-layer key replacing the lower key); `router` and `decisions` replace
the lower object whole. A job entry overrides its mapped agent's entry at runtime; an
agent or job set to `null` masks lower layers and restores native behavior (deleting it
reveals the lower layer). The session layer needs a root session ID
([session scope](../config/session.md)). Flat profile overrides apply `candidate` and
bounded `thinking` fields when present; explicit `--candidate`, `--model`, and
`--thinking` pins override profile choices.

When an agent or job has no configured pool/pin (or resolves via native fallback), the
host delegates natively and inherits destination settings (`mode: "inherit"`), with no
zloop model/thinking overrides sent (and `native` task flags clearing any override).
With a pool or model pin, follow [selection](../routing/choose.md) before launch: the
resolver emits the binding's model ID and bounded thinking (`mode: "override"`), and
adapters apply those controls directly. Ticket `model: standard|deep`
describes workload only and never selects or promotes a model.

## Assignment and outcome

For every delegated assignment, and after an interruption or compaction, use worker
attempts to [register native session identity and verify settings](prepare.md),
[wait](wait.md), [collect](collect.md) and [account for retirement](../resources/retire.md);
the same protocol owns [early design holds](design-hold.md) and their ruling and criteria gate.

Before fan-out, inspect each assignment's configuration, preflight its executor and profile discovery and supported
settings, and select among those combinations. Successful capability evidence is reusable only for the same host session, executor, settings and environment; a change or failed launch
voids it. With no read-only probe, the first real assignment proves availability. A
missing profile or quota failure excludes every candidate sharing that capability or
account; [automatic recovery](recovery.md) picks another in the allowed pool without
another approval. Retry a failed route only after a relevant state change; record the
failure once and apply it to every candidate on that route until registration or access
changes. Fallback never bypasses a permission denial. When availability differs by
effort or profile, pass the exact supported pairs with
[`--eligible-thinking`](../routing/choose.md); a rendered profile is not discovery
evidence. Verify each new attempt's settings against the resolved snapshot and
[record the decision](../routing/report.md). A failed resolution never permits launching
with settings omitted.

The assignment holds: unique assignment ID, canonical repo, worktree, branch and head,
pinned review base, absolute agent and job paths, scope and priorities, job inputs,
[situational skills](skills.md), permissions, model policy and settings, expected
evidence, known source and test entry points, and relevant prior evidence with its revision and applicability limits. It also carries the user's current allowance priority, required deliverable and deferred
optional work, in the compact routing input too; acceptance gates stay part of the
deliverable, and a quota concern does not imply a global model change: choose this assignment by
the accepted priority.
Start a fresh worker context and send the registered `packet` text whole as the opening
message. Workers read the named adapter, agent and job files first, verify the supplied
anchors against their checkout, then fill gaps with bounded reads, widening only when
evidence requires it.

Adapters need direct access to the supplied paths (no remote filesystem translation).
Verify before starting that the executor can fulfil the assignment; configuration does
not prove capability: missing skills, tools, permissions or settings
support block the launch, and recovery may pick another permitted candidate. Use the
executor's own lifecycle; record its run handle and requested and confirmed settings;
count it in core capacity and locks. Collect a complete report attributable to this
assignment and revision; the orchestrator persists read-only workers' reports. A finished
process, settled pane or empty output is not acceptance; apply the shared review and verification gates after collection. On timeout or session loss, reconcile the same run before any
retry and never duplicate uncertain live work. Leave pending approvals to the user and
clean up only this assignment's resources.

## Fan-out

Size a fan-out by how many parts can proceed without each other's results, not by idle
capacity: a question one search or read answers gets no worker, one coherent change gets
one worker. Launch independent siblings together within
[shared capacity](../resources/capacity.md); each assignment states its objective, its
boundary and what the siblings cover, so nothing is repeated or unowned. A worker that
writes its own report returns status, decisive evidence and the report path; a read-only
worker returns its complete report sections. Overlapping or shallow results mean sharper
assignments, not more workers.

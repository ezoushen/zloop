# Models, bindings, roles, and transports

Contents:
- [Models, roles, and pools](#models-roles-and-pools)
- [Transports and bindings](#transports-and-bindings)
- [Allowance and local capacity](#allowance-and-local-capacity)

## Models, roles, and pools

Define each model once under `models.<name>` with a task-fit `description`, ordered
`bindings`, optional shared `thinking`, and optional `roles`.

- `bindings` is an ordered preference list of runtime or direct T3/Orca bindings.
- `roles` lists agent (`builder`, `reviewer`, `verifier`, `researcher`) or job names
  whose derived pool should include the model when not explicitly overridden in
  `agents` or `jobs`. A job without a role-derived or explicit `jobs.<job>` entry
  inherits its mapped agent's pool.
- `thinking` sets bounded reasoning (`{"default":"<label>","allowed":[...]}`). When
  placed on the model, every binding inherits it unless the binding specifies its own
  `thinking` object or sets `"thinking": null` to opt out and keep runtime defaults.

```json
{
  "models": {
    "sol": {
      "description": "Complex implementation, repair and scoped review.",
      "roles": ["builder", "reviewer"],
      "thinking": {"default": "medium", "allowed": ["medium", "high"]},
      "bindings": [
        {"runtime": "codex", "id": "gpt-6.2-sol"}
      ]
    },
    "glm": {
      "description": "Fast open verification and repair.",
      "roles": ["builder", "verifier"],
      "thinking": {"default": "high", "allowed": ["low", "high", "max"]},
      "bindings": [
        {"runtime": "opencode", "id": "opencode/glm-5.3-flash-free"}
      ]
    }
  }
}
```

You can also override derived pools explicitly under `agents.<agent>` or `jobs.<job>`:

- `{"candidates": ["sol", "glm"]}` sets an ordered/explicit candidate pool (optional
  `"fallback": true` triggers automatic fallback behavior where configured).
- `{"model": "sol"}` pins a single model from `models`.
- `null` masks lower configuration scopes and restores native worker defaults.

A model may also declare `cost` (`subscription`, `free`, or `local`), `data`
(`local`, `no-retention`, `provider`, or `trains`), `allowance` (`claude` or `codex`),
and `backend` (a key under `capacity`).

A model whose `data` is `trains` uses prompts to train the provider's models, so it is
unavailable unless a configuration layer sets top-level `"allow_training": true`: a
pool lists it in `unavailable_candidates` with that reason, and an agent pinned to it
fails. The last layer that sets `allow_training` wins; set it only in the
`.zloop/executors.json` of a repository whose code may be used that way.

A subscription candidate whose provider's allowance level is `critical` is likewise
unavailable, with the allowance as its reason, unless a configuration layer sets
top-level `"include_critical_allowance": true` (the last layer wins). A job left with
no eligible candidate by that exclusion is refused with a message naming the allowance
and the setting. A pinned model or a native route on a `critical` host provider is
refused the same way; a model names the reading it spends with `allowance: claude|codex`,
else its worker runtime does.

## Transports and bindings

Each entry in `models.<name>.bindings` uses one of two shapes:

1. **Host-runtime binding:** `{"runtime": "claude|codex|pi|opencode", "id": "<model-id>", "thinking"?: ... | null}`
   reaches the worker runtime through top-level `transports.<runtime>`.
2. **Direct transport binding:** `{"transport": "t3", "provider": "<provider-id>", "id": "<model-id>", "thinking_option"?: "<option>", "environment"?: "<env-id>", "thinking"?: ... | null}`
   or `{"transport": "orca", "agent": "<agent-id>", "id": "<model-id>", "environment"?: "<env-id>", "thinking"?: ... | null}`
   launches directly through T3 Code or Orca without requiring an entry under `transports`.
   Known T3 providers (`codex`, `claudeAgent`, `pi`, `antigravity`, `cursor`)
   supply default `thinking_option` keys; other T3 providers must specify
   `thinking_option` whenever `thinking` is configured.

`transports.<target>` is an ordered array of launch mechanisms (`"subagent"`, `"herdr"`,
`"t3"`, `"orca"`, or object forms) tried in order for host runtime `<target>`:

- `"subagent"` or `{"type": "subagent", "agent"?: "<delegate>", "callers"?: [...]}`
  launches a native child worker. Without `callers`, a `subagent` entry applies only
  when caller and `<target>` are the same runtime.
- `"herdr"` or `{"type": "herdr"}` runs under Herdr when `HERDR_ENV=1`. This fallback
  is available to all orchestrators except Antigravity, which uses T3 exclusively.
- `{"type": "t3", "provider"?: "<provider-id>", "environment"?: "<env-id>", "thinking_option"?: "<option>"}`
  routes `<target>` through T3 Code.
- `"orca"` or `{"type": "orca", "agent"?: "<agent-id>", "environment"?: "<env-id>"}`
  routes `<target>` through Orca orchestration (available ambiently inside Orca sessions
  or explicitly on any non-Antigravity host).

OpenCode workers use `herdr` only: `subagent`, `t3`, and `orca` transports for `opencode`, and any T3 or Orca entry or direct
binding naming `opencode`, `opencode2`, or an `opencode_` instance, are refused, because only the Herdr route runs
them inside an OS sandbox (ADRs 0021 and 0022).

Bindings try same-host `runtime` entries first when reachable, then remaining
bindings in declaration order unless narrowed by `--target-runtime`,
`--target-provider`, or caller reachability. One model may combine host-runtime and
direct transport bindings with runtime-specific IDs and thinking overrides; thinking policy
always belongs to the destination runtime and never borrows another runtime's labels.

### Caller-specific routes

To allow another host to call a `subagent` delegate (for example, calling a Codex or
OpenCode delegate agent from Claude Code while keeping native `"subagent"` for Codex
itself), list the allowed callers on the `subagent` transport entry:

```json
{
  "transports": {
    "codex": [
      {"type": "subagent", "agent": "codex:codex-rescue", "callers": ["claude"]},
      "subagent",
      "herdr"
    ]
  }
}
```

When `callers` is omitted, a `subagent` transport only matches same-host calls (`codex`
calling `codex`). Only an entry matching the active caller host participates.

## Allowance and local capacity

Claude readings come from the status line: add
`printf '%s' "$JSON" | python3 <plugin_root>/scripts/allowance.py record-claude`
to the status-line script, where `$JSON` is its input.

A model may name the local `backend` it runs on, and top-level `capacity` gives each
backend's `slots` with an optional `health` URL and `min_free_memory_percent`:

```json
{
  "models": {
    "deepseek": {
      "description": "Local DGX worker.",
      "cost": "local",
      "data": "local",
      "backend": "dgx",
      "bindings": [{"runtime": "pi", "id": "dgx/DeepSeek-V4.1-Flash-TF"}]
    }
  },
  "capacity": {
    "dgx": {"slots": 4, "health": "http://dgx.local:8000/health"}
  }
}
```

Each lifecycle attempt reserves one slot on its selected backend. Once registration
has stopped, an unregistered reservation is reclaimable 60 seconds after acquisition.
An unfinished registered attempt's lease is reclaimable 60 seconds after acquisition
when its verified local owner is gone or its PID has been reused.
A matching owner or an unavailable identity keeps the slot.

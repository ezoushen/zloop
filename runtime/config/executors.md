# Agent executors and transports

Contents:
- [Configuration examples](#configuration-examples)
- [Transports](#transports)
- [Manual setup and inspection](#manual-setup-and-inspection)

## Configuration examples

Optional files: `~/.config/zloop/executors.json` and
`<canonical-main-checkout>/.zloop/executors.json`. Merge changes into an existing file
rather than replacing unrelated model, transport, or agent entries. The
[configuration schema](../../schemas/executors.schema.json) ships with the plugin; an
optional `$schema` path supports editor checks without altering runtime validation.

On hosts with native delegation, an absent configuration or a `null` agent or job entry preserves
native model and reasoning settings. Antigravity requires a configured T3 route.

To configure shared models across agents and jobs, define them under `models` with
`roles`, `bindings`, and optional `thinking`, and define transport preference order
under `transports`:

```json
{
  "transports": {
    "claude": ["subagent", "herdr"],
    "codex": ["subagent", "herdr"],
    "pi": ["subagent", "herdr"]
  },
  "models": {
    "sonnet": {
      "description": "Fast all-purpose implementation, review, and verification.",
      "roles": ["builder", "reviewer", "verifier"],
      "thinking": {"default": "medium", "allowed": ["medium", "high"]},
      "bindings": [
        {"runtime": "claude", "id": "claude-sonnet-5-5"}
      ]
    },
    "gemini-hydrogen": {
      "description": "Direct T3 provider binding for versatile coding and review.",
      "roles": ["builder", "reviewer"],
      "thinking": {"default": "medium", "allowed": ["low", "medium", "high", "xhigh"]},
      "bindings": [
        {"transport": "t3", "provider": "antigravity_antigravity_pro", "id": "gemini-4-hydrogen"}
      ]
    }
  }
}
```

A job can override its agent's pool under `jobs.<job>` (using `{"candidates": [...]}`,
`{"model": "..."}`, or `null`), and `agents.<agent>` overrides role-derived pools.
Masking an entry with `null` in project or session scope suppresses lower-scope config
for that agent or job and restores native host defaults.

For bounded thinking, specify both `default` and non-empty unique `allowed` labels:

```json
{"default": "medium", "allowed": ["medium", "high"]}
```

`default` must belong to `allowed`. A single-item `allowed` list locks thinking to that
value. Place `thinking` on the model definition to share across bindings, or override or
clear (`"thinking": null`) on individual bindings whose runtime keeps native defaults.

## Transports

Supported transport mechanisms are `"subagent"`, `"herdr"`, `"t3"`, and `"orca"`:

- **Subagent (`subagent`):** uses the active host's native delegation tool. Provide
  `agent` for a named delegate (`{"type": "subagent", "agent": "<plugin>:<agent>"}`)
  and optional `callers` when bridging from another host (for example,
  [caller-specific routes](catalog.md#caller-specific-routes)). OpenCode workers use
  `herdr` only, never `subagent`, `t3`, or `orca`: only that route runs them inside an OS sandbox.
- **Herdr (`herdr`):** built-in transport active when `HERDR_ENV=1` outside Antigravity. Each worker
  runtime falls back to `herdr` inside a Herdr session even if not listed, though
  listing `subagent` first prefers native children when same-host.
- **T3 Code (`t3`):** starts each worker in a T3 thread of its own (`executor_type: "t3"`).
  Antigravity orchestrators require this transport for every worker.
  Direct T3 model bindings set `"transport": "t3"` and `"provider"` on the binding itself;
  host-runtime transports can also list `{"type": "t3", "provider": "...", "environment"?: "..."}`.
  Check runtime reachability offline with `t3_preflight.py --project <repo> [--diagnose]`.
- **Orca (`orca`):** starts each worker through `orca orchestration` (`executor_type: "orca"`),
  active ambiently when `ORCA_TERMINAL_HANDLE` or `ORCA_AGENT_SESSION_ID` is present
  outside Antigravity, or explicitly via `transports.<runtime>` (`"orca"` or
  `{"type": "orca", "agent"?: "...", "environment"?: "..."}`) and direct
  `{"transport": "orca", "agent": "...", "id": "...", "environment"?: "..."}` bindings.

## Manual setup and inspection

The configuration skill can perform setup. For manual inspection, replace
`<plugin_root>` with the maintained zloop directory and prepare its isolated Python
environment once, or use an existing environment with `requirements.txt`:

```sh
python3 -m venv "<plugin_root>/.venv"
"<plugin_root>/.venv/bin/python" -m pip install -r "<plugin_root>/requirements.txt"
```

Validate configuration syntax and inspect effective candidate pools without starting
workers (substitute the active `--host`, `--agent` or `--job`, and repository path):

```sh
"<plugin_root>/.venv/bin/python" "<plugin_root>/scripts/agent_models.py" --repo "<project>" --host claude --agent reviewer --list-candidates
```

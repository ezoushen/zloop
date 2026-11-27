# Routers and profiles

The backend that decision-model routers and checkpoints call is in [decision backend](decision-backend.md).

## Routers and sparse profiles

`agents.<agent>.candidates` (or models listing `<agent>` in `models.<name>.roles`)
forms the allowed pool, without a model default. The optional
`router` chooses the selection strategy. Omission uses host judgment:

```json
{
  "router": {
    "type": "host"
  }
}
```

The host chooses by the routing module's model-routing procedure
within its existing context. Add `instruction` only for user-specific preferences.
An installed routing skill, `{"type": "skill", "skill": "<name>"}`, can call Jev or
another decision model and return the same selection contract. That is a selection interface, not a worker executor;
inspection never loads the skill, calls an API or installs a dependency.
For a service exposing System One directly, use the built-in
decision-model router.

A profile router applies flat per-agent or per-job overrides:

```json
{
  "profiles": {
    "balanced": {
      "builder": {"candidate": "sol", "thinking": "medium"},
      "repair": {"candidate": "sonnet"}
    }
  },
  "router": {"type": "profile", "profile": "balanced"}
}
```

A job name alongside agent names (for example `"repair": {"candidate": "sonnet"}`)
overrides the agent's entry for that job. For a job with its own pool, an agent-level
pin applies only where its candidate is in that pool; a job-level pin must belong to it.
The host and configured `transports` still determine which launch routes exist.
No `choices` wrapper or `<worker-runtime>` nesting is used. Missing `candidate`,
`thinking`, agent, or job leaves that part of selection unchanged; an empty profile
is valid. Profiles do not alter pools or transports. Candidate overrides must belong
to the agent pool and have a reachable binding (filtering with `--target-runtime` and
`--target-provider` when supplied). Thinking must fit the final candidate's policy.

Profile selection precedence is `--config-profile`, then `ZLOOP_PROFILE`,
then the configured `router`. Host/Herdr names never automatically select profiles.
Partial profiles or omitted fields can still require host judgment across remaining
candidates or choices. An explicit user candidate pin (`--candidate`) bypasses
profile overrides; an explicit thinking pin (`--thinking`) wins over profile
thinking.

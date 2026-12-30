# Automatic thinking adjustments

Configure bounded choices with `thinking: {"default":"medium","allowed":["medium","high"]}`
at the model level or per binding (or set `thinking: null` on a binding whose runtime
should keep its native default). The `default` must belong to the non-empty, unique
`allowed` list; a single value locks thinking. See [selection](../routing/choose.md) for
joint model/effort decisions and examples.

Resolve an agent-chosen adjustment with `--adaptive-thinking <label>`.
The resolver rejects it unless the chosen binding has bounded `allowed` thinking, and
enforces membership in `allowed`. Reserve `--thinking <label>` for explicit user
choices within `allowed`; it takes precedence over adaptation and respects the same bounds.

Choose a supported level based on the assignment's complexity and record the
reason, baseline (or inherited), and effective setting in its existing report.
Labels and their ordering belong to the destination runtime; do not guess a
portable ranking. The resolver returns the permission, `thinking_baseline`, any
`thinking_allowed`, and
effective `settings.effort`; adapters apply that result through their existing
controls. The permission allows either direction, but does not require a change.
It applies to new assignments; do not restart a live worker to alter thinking.
Resolution validates configuration, while executor preflight verifies that the
chosen runtime/model supports the requested level.

`thinking` is a runtime label, not a portable numerical budget. The resolver
normalizes it to internal `settings.effort` for existing adapters. The destination
must support the requested model/label pair; do not substitute a prompt instruction
or approximate label. Settings are requested, not confirmed, until native metadata
establishes them. Do not infer the destination from model names or skill prose alone:
inspect the installed invocation contract. Resolved `target_runtime` and `target_provider`
record the chosen destination. Named sub-agent bridges, Herdr workers, T3 workers,
and Orca workers retain `native_dispatch: false` rather than claiming default native execution.

`native_dispatch: true` uses the caller's default native sub-agent (`executor_type: "subagent"`
with empty `executor_config`) and permits native profile rendering. Named sub-agents,
Herdr workers, T3 workers, and Orca workers use their transport's controls. Never also spawn a
default native worker after selecting another transport or binding.

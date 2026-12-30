# Managed dispatch decisions

Reconsider approved unfinished work at dispatch, completion and resume. Decompose
useful independent work without manufacturing workers for a coherent small task.
Use configured routes, isolate concurrent writers and retain one integration owner.
The saved policy survives continuation; it grants no permission, provider or merge authority.

Inspect the run before deciding its next pass:

```sh
python3 <plugin_root>/scripts/dispatch_state.py inspect --card <card>
```

The result supplies current revision, known unfinished assignments, active workers,
gaps and JSON input templates. Include approved remote-tracker work too: inspection
cannot discover unrecorded work or external account use. Reconcile native handles,
reservations and [shared capacity](../resources/capacity.md); evidence must establish
available allowance, rather than assume the scheduling ceiling is capacity.

Write each complete job packet with `assignment`, `attempt`, `dispatch_card` and
`execution` headers. Resolve it through the configured router and save the full
result at its absolute `execution` path:

```sh
python3 <plugin_root>/scripts/agent_models.py --repo <repo> --host <host> --job <job> \
  --dispatch-card <card> --assignment-id <attempt> --assignment <packet> --worktree <worktree>
```

Complete a `selection_required` response through the existing selection procedure.
For decision calibration, also supply `--journal`. Keep using the board scheduler
for ticket eligibility and integration checks.

Fill the inspected input template with the admission decision and its evidence:

```sh
python3 <plugin_root>/scripts/dispatch_state.py plan --card <card> \
  --expected-revision <revision> --input <batch.json>
```

`plan` also seals each local ticket's acceptance contract, the `schemas/acceptance-freeze.schema.json`
record: the digest of its acceptance section, every code criterion's `Verify` line, test claim and named test
paths, the assigned base, and the mode and blob each named path holds there. Backticked Verify commands use POSIX
shell quoting for literal paths. A `#` inside a word remains part of the filename. A pytest selector such as
`tests/test_value.py::TestValue::test_old` freezes the file before `::`. A dotted unittest selector resolves to
its tracked or declared module file under the command's working directory. When the command names tests through
`..` or a literal `cd <dir> &&`, declare the claimed file on one `Test file:` line using its normalized path
from the worktree root. Other resolved test paths in the same command are frozen automatically. For example,
`cd tests && pytest ../tests/test_value.py test_support.py` can claim `Test file: tests/test_value.py` and
freezes both files. Every inferred file must exist at the assigned base. Use the single `Test file:` declaration
for a new file or to identify the claimed file when the command selects it dynamically. A directory-local check
that names no test file needs no declaration. Write the Verify steps directly so planning can inspect them.
Inline shell payloads such as `sh -c` and `eval` are refused. If a named test's working directory cannot be
resolved, run the check from the worktree root or use a literal directory. Planning identifies the criterion
when it refuses a blank code Verify line.
Registration refuses a managed local ticket with no freeze or one sealed at another base.
Acceptance verifies it at the returned head: a changed
criterion, command or expected evidence, a commit not based on the frozen base, or any byte, mode, removal or
rename of a path the acceptance names is refused. Tests in other paths and new named files pass, so put the
claimed test in a new file the criterion names. Check one yourself with
`dispatch_state.py verify-freeze --card <card> --attempt <attempt> --head <sha>` (exit 1 lists the findings).

Launch selected siblings through the active adapter without waiting for one another.
The launcher records a claim for each assignment and packet digest before starting it: the `managed_launch.py` hook covers a native worker tool, T3's `delegate_task` or `t3_thread_launch`, and a shell `t3 thread start`; `herdr_launch.py` and `transport_orca.py start` record claims directly. The hook reads a shell command unexpanded, so write the startup probe or packet in it, not `"$(cat …)"` or `-`.
Registration keeps the matching claim; a missing or mismatched claim records
`unclaimed-launch` and holds the owner's stop pending [reconciliation](collect.md#accept-and-record-outcomes).
Older call-ID-only claims prevent duplicate launches but cannot prove the packet in a
new registration. Verify startup, arm the completion wake after delivering the assignment,
and verify the returned result separately. Follow inspection gaps after collection or
resume. Use [managed controls](control.md)
for phase changes, pause and completion.

A failed launch can leave a claim. Prove that the child did not start, or stop it and
reconcile its owned work, before `dispatch_state.py release --card <card> --attempt
<attempt> --expected-revision <revision> --evidence <absolute-proof-file>`.
Never release an uncertain live child merely to retry.

The scripts check provenance, admission and recorded dependencies/conflicts. They
cannot judge a decomposition, the meaning of capacity/restriction evidence, or
whether the running host actually loaded its hooks. Verify those facts; on-disk
identity alone and unrestricted hand edits do not establish the workflow guarantee.

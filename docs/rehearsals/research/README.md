# Two questions before choosing a direction

These are candidate missing questions inferred from changes. They say nothing
about anyone’s private knowledge or time saved. The ticket names are local
rehearsal IDs. The [replay](replay.py) reads Git objects without changing the
checkout. Run from the repository root with the plugin Python and compare the
[observations, packs, attempts and raw pairs](observations.json).

```sh
python3 docs/rehearsals/research/replay.py > /tmp/research-replay.json
git show 5bdc7b45^:scripts/human_intent.py
git show 5bdc7b45 -- hosts/pi/bootstrap.ts
git show 009940f8 -- hosts/pi/bootstrap.ts scripts/autopilot_card.py
git show 702cf139^:benchmarks/spawn_trace.py
git show 702cf139 -- benchmarks/spawn_trace.py tests/test_inprocess_cli.py
```

## Legacy take-over

At `5bdc7b45^`, which hosts can attribute the initiating turn, and how many
messages does a second take-over need after a card write? The parent already
answers part of this. The managed route uses T3 turn provenance in
`run_control.py`. Its native readers distinguish Codex, Pi, Claude, OpenCode and
T3 records. The legacy route calls `verify` with a digest of the whole view.
The source predicts a different challenge after each write. I found no paired
trace in the parent documenting repeated cost across the routes.

For ticket `takeover`, D1 leaves the helper provisional. E1 is a **synthetic verifier-level trace**. It supplies two different card
texts and substitutes a challenge reply in each simulated T3 web item. It
does not run the Pi extension, transport messages or perform real card writes.
Both requests need a command and a fresh reply. Gate 1 blocks adopting the
helper while the one-message alternative is unresolved. Only then inspect the
helper addition and later removal. E2 runs the later parser and turn verifier
on the same two commands with synthetic fresh, attributable turns. Both pass
on the first message. D2 supersedes D1 for this verifier scenario.
E1 stays under `95f9553f` and E2 runs under `009940f8`. Each attempt pins
the two executed Python modules and the exact injected fixture program.
The replay checks the original attempt, finding and result bytes after E2.
The retained JSON contains both findings and the input digests by name. A host without T3
turn provenance still needs its own evidence. This replay does not certify
those hosts. Full-card confirmation retains the separate challenge in
[ADR 0030](../../adr/0030-the-owners-message-counts-whoever-relays-it.md).

## Tracer

At `702cf139^`, can the audit hook still find its log after the CLI replaces
the environment? The parent reads the variable at each spawn. It sets it at
startup in the cost driver. Neither operation demonstrates survival across
replacement. Run the pinned hook as sitecustomize, clear the child environment
and spawn Git. E1 records the missing variable and no event. One light pack
makes `tracer/01` ready to capture the path before replacement. The later fix
counts exactly one Git version event. Another interview or separate research
worker would add no evidence for this question.

After warming both paths, the same local process alternated which ran first
over 30 pairs. Both write the same decision and call the scheduler’s ungated
benchmark helper on one ticket. The enabled path checks the gate once
before that call. The enabled path also starts a fresh local probe, retains its bytes,
writes the ledger and mapping, renders and checks the pack and binds the ticket.
The timer excludes temporary directory setup and cleanup. This is a scripted
Intent-to-ready measurement. Neither path invokes a worker launcher, model
or owner prompt. Those counts follow from the script, without host telemetry.

Median paired overhead was **29.11 ms**. Nearest-rank p95 (29th sorted
difference) was **32.92 ms**, below the 1,000 ms limit. The added subprocess
is the local probe. Raw durations are nanoseconds. This result applies to this
machine and fixture only.

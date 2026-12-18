---
name: refresh-executors
description: "Detect which models and executors this machine can run, then set up executors.json from that detection with a researched draft of roles, or refresh an existing one: renames applied, each judgment change asked."
disable-model-invocation: true
argument-hint: "[--scope user|project]"
---

# refresh-executors

First read: the runtime bootstrap (`../../bootstrap.md`), the host session part.

Contents:
- [Detect](#detect)
- [Choose the layer](#choose-the-layer)
- [First run](#first-run)
- [Refresh an existing configuration](#refresh-an-existing-configuration)
- [Validate and write](#validate-and-write)

The user runs this command; the agent never starts it on its own, from a timer or for a worker. It is also how
`/zloop:setup` creates a first configuration and changes which executors one lists, through the same
script and validator. Run every step below in this conversation and write nothing the user has not seen. Run
`scripts/refresh_executors.py` (under the plugin root) with the plugin's `.venv/bin/python`; `--repo` is the
canonical project checkout, as for `agent_models.py`.

## Detect

1. In a T3-hosted session, call `orchestrator_capabilities` with no `search`, then with a `search` for each
   configured T3 binding id the answer lacks. Save the answers in a scratch file as a JSON list of
   `{"search": <text or null>, "answer": <the result>}`. Outside T3 there is no such list: T3 reports `unknown`, so
   say so.
2. Run `detect --repo <project> [--t3-catalog <file>]`. It checks the claude, codex, pi and opencode CLIs (sign-in
   and each one's own model list), the T3 catalog, each local backend's health URL and the Herdr session. It runs
   nothing that refreshes a credential or a catalog, repairs, or starts a server. When a T3 provider's list is not
   `complete` and another source lists a model id it lacks, search for that id, add the answer to the file and run
   `detect` again, until the answers add no new model.
3. Run it once more with `--save`. That replaces only the snapshot under `$XDG_STATE_HOME/zloop/`, after comparing
   with the snapshot it replaces.
4. Show the user each source's status and evidence. Then show every configured binding that is not `available` or
   that names a `successor`, and the changes since the last snapshot. Herdr reports only whether this is a Herdr
   session; it lists no models.

Detection is advisory. Never remove or change a pin, binding, provider or transport because a probe reports it
`unavailable` or `unknown`. A pinned model that disappears or a provider that signs out keeps its pin; the snapshot
records it, and launching it keeps failing closed until the user changes the configuration.

## Choose the layer

The target is `~/.config/zloop/executors.json` (user scope), or `<project>/.zloop/executors.json` when that file
exists. `--scope user|project` chooses either. Name the target before proposing anything. Session overrides stay
with `/zloop:setup`.

## First run

With no executors.json in either layer, `propose --repo <project> [--t3-catalog <file>]` prints a starter. It lists
each available current model under its own id, with one entry per id across sources and a binding for each source.
It has no roles, thinking, pins or transports. It has no local models either: a model a local backend serves names
that backend, whose `capacity` entry detection reports but never creates. Ask whether to add one.

1. Research the starter's models from the providers' official documentation, following the
   [research procedure](../research/SKILL.md). Cite the source of every claim about a model's strengths, limits,
   context or cost. Third-party rankings and memory are not sources.
2. Draft a role assignment: for each model, a description of the work it fits and the agents or jobs in its
   `roles`. Leave a role out where no cited source supports it, and say so. Show the draft as one table of model,
   roles, description and sources.
3. Ask which models to keep and which roles to change. Change only what the user names; everything else stays as
   drafted. Every role pool must keep a candidate on each host the user runs zloop in, and a model bound only to
   another runtime reaches that host only through `transports`. When the user runs several hosts, ask whether to add
   them.

## Refresh an existing configuration

`propose --repo <project> [--t3-catalog <file>]` prints the target layer as detection leaves it. A binding id its
source has replaced with a listed successor is renamed. Detection owns these renames and the availability marks: it
applies the renames itself and keeps the marks in the snapshot, never in the file. Show the renames.

Everything else is the user's judgment: roles, thinking, descriptions, pins, router, profiles, decisions and
transports. Ask about one change at a time, each with the detection that prompted it. A new model detected? Ask
whether to add it, and research its roles as in the first run. A rename that leaves a description naming the old
model? Ask about that description. The user may skip any question. A vanished model or a signed-out provider is
reported, not offered as an edit.

## Validate and write

1. Save the proposed configuration (the `config` object only) to a scratch file. Run
   `apply --repo <project> --proposal <file> --host <host>`, with the current host and each other host the user
   runs zloop in.
2. `apply` checks the file against the schema. It then resolves every agent, job and profile through
   `agent_models.py` from each host, with the proposal in place of the target layer; a pool with no candidate that
   can launch there is refused. A pin, or a pool whose every candidate is on a provider whose allowance is critical
   right now, is refused too; that passes once the allowance recovers. Local health URLs are not checked here:
   detection reports a backend that does not answer. Last, it looks for a managed run of this project that is not delivered or
   merged and holds a route receipt over the target. Writing would change the configuration hash such a receipt
   carries, so its launches would be refused. A refusal exits 1 with its reason; show it, then fix the proposal with
   the user or stop. Without `--write` such a run shows as `blocked`. `apply` sees only this project's runs, and
   every receipt also carries the user file: before a user-scope write, ask whether a managed run in another
   project is under way.
3. Show the diff. After the user confirms, run the same command with `--write --base-sha256 <the base_sha256 shown>`.
   It replaces the file atomically and writes no backup. If the file has changed since, it refuses; show the new diff.
4. Report the saved path, and show the effective pools with the setup command's read-only inspection.
   Saved settings are not proof that a worker can launch; launch preflight still checks each one.

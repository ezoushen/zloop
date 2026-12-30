# Managed run controls

Use managed controls for a merge grant, explicit pause provenance or an
external continuation supervisor. Existing cards remain legacy until explicitly adopted;
their declarations do not authorize automated recovery.

Adopt a confirmed card's current decisions:

```sh
python3 <plugin_root>/scripts/run_control.py adopt <card> --source <confirmation-reference>
```

Add `--allow-resume` only if the card already permits unattended allowance
recovery. Adoption records existing decisions. A merge grant is recorded by a
[take-over](#take-over-a-managed-run). A `waiting-on-user` exit leaves the pending
transition and delivery evidence intact.
Inspect state with `run_control.py status <card>`. Before launch and after
completion or resume, follow [dispatch inspection](dispatch.md). Both inspections
use the control record when its Markdown projection is missing or matches the exact
view left by an interrupted publication. Inspection is read-only; a retried
control command republishes the Markdown and finishes the decision.

The control record owns the run's grants and phase. For other mismatches, inspect
the saved record and observed edits before reconciling. Never remove the control
record to return the run to legacy mode.
Restore the canonical view with `restore-view <card>
--expect-view <reviewed-card-sha256> --source <review-reference> --request-id <id>`.
The command checks `<reviewed-card-sha256>`, the reviewed bytes' hash, before
replacing the view and keeps the displaced bytes in the private control record.
Supervisors must leave divergent views for explicit reconciliation.

`run_control.py pack <card>` hands a workstream to another orchestrator, writing
`handoff.json` beside the card: the revision (`control:<n>` of a managed run, `card:<SHA-256 of the
card bytes>` of a legacy card) and SHA-256 of the exact bytes of the card, the alignment brief, the ledger,
`issues/*.md` and every file under `reports/` (any extension: machine state, receipts, the
worker database with its WAL). Lock, shared-memory and atomic-write
staging files are told by final filename, so durable files under a `.lock` directory are included
([schema](../../schemas/handoff.schema.json)). Pack while writers are idle. The receiver runs
`run_control.py verify <card>`, printing `ok`, `stale`, `changed`, `missing` and `extra` and exits 1
unless the revision matches and no file differs. A symlink in scope or a manifest path outside scope exits 2.
So do empty or dangling symlinks at either optional directory root. Missing `issues/` or
`reports/` is allowed. Failing to list one, or a nested reports directory,
exits 2 and keeps the previous manifest.

For an actual user pause, use the bound host's native record:

```sh
python3 <plugin_root>/scripts/run_control.py pause <card> \
  --runtime codex --native <absolute-native-record> --expect <revision> \
  --request-id <unique-id> --reason 'user took control'
```

A stop-hook
diagnostic is not user intent. The script checks provenance and ordering; unrestricted
filesystem access still prevents that record being a cryptographic authority.

## Verify human intent

What the user types here is proven two ways; relayed messages have their own, **Relayed** below.
`autopilot_card.py intent-probe [--native <record> --runtime <host>]` prints which this session has and
the form of a confirmation's ask, or why it has none (exit 1). Ask once, in that form: a question tool's answer
never passes.

**Where the session holds T3's credential,** a legacy take-over is the `autopilot --take-over` the user typed
in the T3 app to start the current turn, after the card last changed: run the take-over in that turn and ask
nothing more. On a refusal, show its reason and wait for them to type it again.
For a full-card confirmation, run the gate with the intended card. When it returns a scoped request, show the user
the card and proposed provider sessions and ask them to
send the exact text from the gate, including the `zloop-intent:` line, in the
bound T3 conversation. Retry on their reply; continue once it succeeds.
A refusal printing no text to send names why the session
cannot read its conversation; no message passes until that is fixed.

The gate verifies the loopback listener against the runtime record in the OS
account's protected T3 directory, reads with the inherited MCP credential and follows the same run's messages
across pages. The confirmation gate requires
one fresh user item from the web or mobile app and binds its text to the card,
thread, action and revision. Copied transcripts and CLI projections
lack this authority. An unavailable binding, transport or complete read reports
`waiting-on-user`.

**Elsewhere** the session's own conversation record is the proof. Add
`--native <absolute-native-record> --runtime <host>` to `confirm` or `take-over`: the host's file
for a session this shell exports. A confirmation is the user's own message there, equal to `--words` and
typed after the card last changed. Run `confirm` before asking, so a card it refuses as written is fixed
first; then show the card, ask and confirm with the reply.
A legacy take-over is their latest typed autopilot command there, `autopilot --take-over`, after the card
last changed. A card that names sessions or a T3 conversation is decided only from one of them; from
any other, confirm a fresh run card.

**Relayed.** A message the owner sent counts at every gate, local delivery and merge grant included, from
whatever bot or tool. Add `--authorize` to `autopilot_card.py confirm|take-over` or `run_control.py resume`: it
records one request for the exact action, run, card, revision and target, sends the owner an approval card and ends
`waiting-on-user`. Then ask the owner. Their answer is either:

- **Any later message of theirs.** The relay passes its `messageId`, `replyTo` (empty for none) and exact `text`. Read the
  words yourself: only a yes to this action counts. Save the three as a JSON file and repeat the command with
  `--message <file>` replacing `--authorize`. The gate asks the authorization service whether the owner's account
  sent that text. The message must be newer than the request, name the run's slug if another run also waited, and
  not have authorized anything before; the card must be unchanged. A relay without all three proves nothing: ask.
- **The approval card.** Repeat the same command. It passes once on `approved`; `pending` keeps waiting, and any other
  decision is refused or stops, so the next run asks again.

The card records `authorized(<request>:<statement>:account-only:human-presence-unproved)`: proof is of the account, not a person's presence. `external_authorization.py requests <card> --check` prints requests and words. An unreachable
service or a refused call changes nothing. `authorizer_transport.py` describes its out-of-repository
configuration; `config --check` validates it, and `--message` needs the service to give zloop's role
`verify_observation`.

Full confirmation records the verified conversation in `intent-thread:` and
adoption preserves it. Relay and by-rule setup can record the current T3
conversation for future verification. The `session:` list routes execution.
For an older card without a conversation binding, continue ordinary PR-only work.
Confirm a fresh run card in T3 before a legacy or managed take-over from a session that holds T3's credential.

For legacy take-over, run `python3 "<plugin_root>/scripts/autopilot_card.py"
take-over <card> [--effort <level>] [--dispatch-effort <level>]
[--review-effort <level>]`; inside the card's grant it needs no proof. It keeps the card's levels unless a level flag is
given. It moves the terminal state to `history:`, clears `terminal:` and its
previous merge authorization, and retains the phase. It rewrites `session:` to the host sessions exported
here and the T3 thread, and refuses a shell that exports no host session unless `--authorize` does;
run it even on an active card with an unchanged goal, so the card names its running host session.

## Take over a managed run

The authority is the card's grant while it holds, the user's typed command,
`autopilot --take-over` with `--auto-merge` for a merge, or their relayed message
([Verify human intent](#verify-human-intent)): `--message <file>` replacing `--runtime` and `--native`. Inside it,
`resume --grant` needs no command (not after a user pause or unrecorded merge), `merge` no recorded grant.

```sh
python3 <plugin_root>/scripts/run_control.py resume <card> \
  --runtime <host> --native <absolute-native-record> --expect <revision> \
  --request-id <unique-id> --reason <reason> [--merge-pr <number> | --merge-base <planned-base>]
```

Add the user's typed level flags (`--effort`, `--dispatch-effort`, `--review-effort`); `--timed` and `--wake`
refuse them. `--grant`, `--authorize`, `--message` apply only passed ones; on a typed `--native` resume they
must give the command's levels.

The script reads the latest autopilot command the user typed in a session the card
binds, from that host's native record. The command follows the run's last user decision
and, for an ended run, the decision that ended it. A command changes one run once.
Where the session holds T3's credential, the script also requires that a person started
the current turn of the bound T3 conversation from the T3 app with that command. Elsewhere
the native record is the proof; the message an agent launched a T3 thread with does not count there, and it
grants no merge on a card a relay confirmed.
A session the card does not bind cannot take the run over; the user types it in one it binds.

`--auto-merge` typed with the command is the merge grant, for this run's own workstream
branch. Pass its target in the same `resume`: `--merge-pr <number>` for the existing PR from
that branch, or `--merge-base <planned-base>` with that branch checked out. On a run that has
not ended, the command that started it carries the flag, typed before or after the goal:
adopt the confirmed card, then record the grant. It first verifies
required checks for the scoped base and rechecks the PR's destination. A take-over can add the current provider session,
keeping the routing one. Host decisions cannot override a
user pause. `autopilot_card.py phase` records validated phase changes through the
control record.

A resume timer runs `resume <card> --timed` (with `--expect`, `--request-id`, `--reason`) or legacy
`take-over <card> --timed`, no typed command or grant; `end --timer/--resume` records those lines.

Host decisions use `end <card> --terminal <state> --source <evidence-reference>`
with the same revision, request ID and reason. A user pause
needs the `pause` command; delivery passes the existing gates. A card with
`delivery: pr-only` refuses the `delivered-local` transition.

Submit through `merge <card> --expect <revision> --merge-pr <number>
--head <reviewed-sha> --method <approved-method>`. The grant binds the
origin repository, base, and PR or planned workstream branch; under the card's grant the head is the `review_head`. The command
rechecks the target and required checks, then requires one GitHub answer that shows the
PR open at the granted base and reviewed head and in GitHub's own `clean` merge state. It records the one-use submission under the control
lock, then makes one merge call to GitHub with the reviewed SHA and approved
method: no queue, automatic merge or admin override.

The submission records a fresh GitHub readback. To record terminal `merged`, read the
revision and use `end --terminal merged`, whose gate rereads the PR and
requires matching repository, number, base, head and merged state. GitHub enforces
the head at submission; readbacks before and after the call verify the base.
On an uncertain result, use readback to reconcile the existing submission. A new
submission requires a fresh grant.

While paused, collect running work and keep its evidence; continuation waits for resume.

For due unattended continuation, use the [external supervisor](supervisor.md).
For evidence recovery use authorize_recovery on the bound owner command, then
reserve_recovery under the control lock. Reconcile interrupted reservations as
spent. Only the exact probe may run, once. No readiness follows.

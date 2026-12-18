# Managed run controls

Use managed controls for a merge grant, explicit pause provenance or an
external continuation supervisor. Existing cards remain legacy until explicitly adopted;
their declarations do not authorize automated recovery.

After the existing card is confirmed, adopt its current decisions:

```sh
python3 <plugin_root>/scripts/run_control.py adopt <card> --source <confirmation-reference>
```

Add `--allow-resume` only when the card already permits unattended allowance
recovery. Adoption records existing decisions. A merge grant is recorded by a
[take-over](#take-over-a-managed-run). A `waiting-on-user` exit leaves the pending
transition and delivery evidence intact.
Inspect managed state with `run_control.py status <card>`. Before launch and after
completion or resume, follow [dispatch inspection](dispatch.md). Both inspections
use the control record when its Markdown projection is missing or matches the exact
view left by an interrupted publication. Inspection is read-only. Retrying the
control command republishes the Markdown and finishes the original decision.

The control record owns the run's grants and phase. For other mismatches, inspect
the saved record and the observed edits before reconciliation. Keep the control
record in place. Removing it to return the run to legacy mode is prohibited.
After deciding to restore the canonical view, use `restore-view <card>
--expect-view <reviewed-card-sha256> --source <review-reference> --request-id <id>`.
Supply the SHA-256 of the exact bytes reviewed. The command checks that hash before
it replaces the view and retains the displaced bytes in the private control record.
Supervisors must leave divergent views for explicit reconciliation.

To hand a workstream to another orchestrator, run `run_control.py pack <card>`. It writes
`handoff.json` beside the card: the revision (`control:<n>` of a managed run, `card:<SHA-256 of the
card bytes>` of a legacy card) and the SHA-256 of the exact bytes of the card, the ledger,
`issues/*.md` and every file under `reports/` of any extension, such as machine state, receipts and the
worker database with its WAL. The final filename determines whether a file is a lock, shared-memory or
atomic-write staging file. Durable files under a directory ending in `.lock` are included
([schema](../../schemas/handoff.schema.json)). Pack while writers are idle. The receiver runs
`run_control.py verify <card>`: it prints `ok`, `stale`, `changed`, `missing` and `extra` and exits 1
unless the revision matches and no file differs. A symlink in scope or a manifest path outside that scope exits 2.
This includes empty or dangling symlinks at either optional directory root. Missing `issues/` or
`reports/` directories are allowed. An error listing either directory or a nested reports directory
exits 2 and leaves the previous manifest intact.

For an actual user pause, use the bound host's native conversation record:

```sh
python3 <plugin_root>/scripts/run_control.py pause <card> \
  --runtime codex --native <absolute-native-record> --expect <revision> \
  --request-id <unique-id> --reason 'user took control'
```

Use the actual user command from the bound host's native record. A stop-hook
diagnostic is not user intent. The script checks provenance and ordering; unrestricted
filesystem access still prevents that record being a cryptographic authority.

## Verify human intent

A full-card confirmation or a legacy take-over is proven one of two ways.
`autopilot_card.py intent-probe [--native <record> --runtime <host>]` prints which this session has and
the form of the ask, or why it has none (exit 1). Ask once, in that form: a question tool's answer passes neither.

**Where the session holds T3's credential,** run the gate with the intended card
and action. When it returns a scoped request, show the card, action
and any proposed provider sessions to the user. Ask them to
send the exact text from the gate, including the `zloop-intent:` line, in the
bound T3 conversation. Retry the same gate in the turn that handles their reply
and continue after the retry succeeds. A refusal that prints no text to send names why the session
cannot read its conversation; no message passes until that is fixed.

The gate verifies the loopback listener against the runtime record in the OS
account's protected T3 directory and reads with the inherited MCP credential.
It follows the T3 messages view across pages for the same active run. It requires
one fresh user item from the web or mobile app and binds its text to the card,
thread, action, revision and target. Copied transcripts and CLI projections
lack this authority. An unavailable binding, transport or complete read reports
`waiting-on-user`. The PR-only relay and confirmation by rule remain available
where the run card permits them.

**Elsewhere** the session's own conversation record is the proof. Add
`--native <absolute-native-record> --runtime <host>` to `confirm` or `take-over`: the host's file
for a session this shell exports. A confirmation is the user's own message there, equal to `--words` and
typed after the card last changed. Run `confirm` before asking, so a card it refuses as written is fixed
first; then show the card, ask and confirm with the reply.
A legacy take-over is their latest typed autopilot command there, `autopilot --take-over`, after the card
last changed. A card that names sessions or a T3 conversation is decided only from one of them; from
any other, confirm a fresh run card.

A [verified attestation](../resources/attestation-providers.md) can authorize
confirmation, phase changes or take-over. The confirmation records PR-only delivery.

An independent authorization service can authorize the same three actions, never a merge:
pass `--authorize` to `autopilot_card.py confirm|phase|take-over` or `run_control.py resume`.
The first run opens one request for the exact action, run, card, revision and target, valid for at
most an hour, and ends `waiting-on-user` naming the request id; the owner decides it outside
zloop. Run the same command again: only an `approved` decision from an account-only origin, for that
unchanged scope and not yet used, advances, once. The card records
`authorized(<request>:<statement>:account-only:human-presence-unproved)`, delivery stays PR-only, and
`external_authorization.py requests <card> --check` prints the request record (exit 1 when invalid).
A pending answer keeps waiting. A `consumed` answer advances the same way only as this client's own approval whose
answer was lost, under the conditions `external_authorization.py` states; any other is a replay.
`expired`, `revoked` and `invalidated` stop the gate, and a replay, `mismatch` or `rejected` refuses it: the record
keeps the decision and the next run opens a new request. An unknown request at `decision` marks the record `void`, and
the next run opens a new request for the same fields. An unreachable service, a timeout or another refused call
(HTTP 401, a bad argument or an overlong card) changes nothing. The service is reached by MCP over HTTPS as `authorizer_transport.py` describes; its configuration
lives outside the repository, and `authorizer_transport.py config --check` validates it (exit 1 when invalid).

Full confirmation records the verified conversation in `intent-thread:` and
adoption preserves it. Relay and by-rule setup can record the current T3
conversation for future verification. The `session:` list routes execution.
For an older card without a conversation binding, continue ordinary PR-only work.
Confirm a fresh run card in T3 before a legacy or managed take-over from a session that holds T3's credential.

For legacy take-over, run `python3 "<plugin_root>/scripts/autopilot_card.py"
take-over <card> [--effort <level>] [--dispatch-effort <level>]
[--review-effort <level>]`. It keeps the card's levels unless a level flag is
given. It moves the terminal state to `history:`, clears `terminal:` and its
previous merge authorization, and retains the phase. It rewrites `session:` to the host sessions exported
here and the T3 thread, and refuses a shell that exports no host session unless an attestation or external
authorization (`--authorize`) authorizes it;
run it even when the card is
active and its goal is unchanged, so the card names the host session that runs it.

### Pi take-over

Pi runs the legacy card gate before responding to a two-line T3 take-over with `zloop-intent:`.
The first line accepts `autopilot --take-over`, `/zloop:autopilot --take-over`, or `$autopilot --take-over`.
Ask for that challenge without level flags: the extension applies none, so the card keeps its levels.
Continue when the extension reports that it transferred the card to the current Pi session. If it
reports a refusal, show its message and wait. If no receipt appears, reload the extension or
run the legacy gate directly and check the card's `session:` before continuing.

## Take over a managed run

The command the user typed is the authority: `autopilot --take-over`, with
`--auto-merge` for a merge grant.

```sh
python3 <plugin_root>/scripts/run_control.py resume <card> \
  --runtime <host> --native <absolute-native-record> --expect <revision> \
  --request-id <unique-id> --reason <reason> [--merge-pr <number> | --merge-base <planned-base>]
```

The script reads the latest autopilot command the user typed in a session the card
binds, from that host's native record. The command follows the run's last user decision
and, for an ended run, the decision that ended it. A command changes one run once.
Where the session holds T3's credential, the script also requires that a person started
the current turn of the bound T3 conversation from the T3 app with that command. Elsewhere
the native record is the proof, so a message relayed into the session as a prompt counts as the user's.
A session the card does not bind cannot take the run over: the user types the command in one it binds.

`--auto-merge` typed with the command is the merge grant, for this run's own workstream
branch. Pass its target in the same `resume`: `--merge-pr <number>` for the existing PR from
that branch, or `--merge-base <planned-base>` with that branch checked out. On a run that has
not ended, the command that started it carries the flag, typed before or after the goal:
adopt the confirmed card, then record the grant. The script verifies
required checks for the scoped base and rechecks the PR's destination before it records the
grant. A take-over can add the current provider session
while retaining the original routing session. Host decisions cannot override a
user pause. `autopilot_card.py phase` records validated phase changes through the
control record.

Host decisions use `end <card> --terminal <state> --source <evidence-reference>`
with the same expected revision, request ID and reason. A user pause still requires
the native command. Use existing delivery gates to establish delivery. A card with
`delivery: pr-only` refuses the `delivered-local` transition.

Submit through `merge <card> --expect <revision> --merge-pr <number>
--head <reviewed-sha> --method <approved-method>`. The grant binds the
origin repository, base, and PR or planned workstream branch. The command
rechecks the target and required checks, then requires one GitHub answer that shows the
PR open at the granted base and reviewed head and in GitHub's own `clean` merge state. It records the one-use submission under the control
lock, then makes one merge call to GitHub with the reviewed SHA and approved
method: no queue, automatic merge or admin override.

The submission records a fresh GitHub readback. To record terminal `merged`, read the
current revision and use `end --terminal merged`. The gate reads the PR again and
requires matching repository, number, base, head and merged state. GitHub enforces
the head at submission, while the base is verified by readbacks on either side of the
call. On an uncertain result, use readback to reconcile the existing submission. A new
submission requires a fresh grant.

While paused, collect already running work and preserve its evidence. Productive
continuation and acceptance wait for authorized resume.

For a due unattended continuation, use the [external supervisor](supervisor.md).

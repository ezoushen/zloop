# Attestation providers

The installed verifier reads pinned Ed25519 public keys from this registry. Each
JSON property maps a provider ID to a raw 32-byte public key encoded as 64
lowercase hex digits. The registry ships empty. The deployment installs its
provider pin with this command against its copy of this registry, and the
verifier uses the pin directly with no signing seed or private key.

```text
python3 scripts/attestation_pin.py set --provider <id> --key <64 lowercase hex>
```

Pass `--replace` to install a different key over an existing pin, and
`clear --provider <id>` to remove one. Edits follow symlinks and preserve the
registry's file mode. A persistent `<registry-name>.lock` file beside the
resolved registry target serializes edits. A refused command leaves the
registry bytes unchanged.

```json
{}
```

Run `python3 scripts/human_intent.py providers --check` to validate the registry
and print its provider IDs. The check exits 0 for a valid registry and 1 for an
invalid registry.

## Dependencies and host requirements

Both commands need the `jsonschema` package: `attestation_pin.py` imports
`human_intent.py`, whose schema validation imports it. Without it, `set` exits 1
with `attestation provider schema validation is unavailable`, while
`human_intent.py providers --check` exits 1 with `invalid attestation provider
registry` — the same message it gives for a missing or malformed registry.
Verification needs `cryptography`. Where the plugin's virtual environment is not
active, run them as
`uv run --with jsonschema --with cryptography python3 scripts/attestation_pin.py ...`.

The lock uses `fcntl`, so these commands run on POSIX hosts (macOS and Linux)
only; there is no Windows path.

`--key` validates 64 lowercase hex digits, not a curve point, so a well-formed
wrong key installs successfully and fails at confirmation. Verify one known proof
after installing.

The lock is created with the installer's umask and the registry keeps its existing
mode, so a verifier running under another account needs the registry readable to
it: `0644`, or a shared group. An account that installs rather than verifies also
needs the lock writable, because it is opened for append.

A deployment that wants a clean checkout keeps its pin outside the repository:
point `ZLOOP_ATTESTATION_REGISTRY` at an external registry, for example
`/etc/zloop/attestation-providers.md`, for both `attestation_pin.py` and the
verifier. The default is this file, so installing a pin here leaves the checkout
modified and `run_check` stops recording the tested commit in its receipts; an
external registry keeps that clean-head receipt intact. Use an absolute path: the
value is taken as given, so `~` is not expanded and a relative path resolves
against the caller's working directory. The parent directory must already exist;
the commands never create it.

The [attestation schema](../../schemas/attestation.schema.json) defines the
detached proof. Its `signature` field contains the 64-byte Ed25519 signature in
lowercase hexadecimal. Join the following fields with `|` and encode them as
UTF-8, with no trailing newline.

```text
provider|card|action|scope_sha256|issued_at|expires_at|nonce|chat_message_id
```

`scope_sha256` is the lowercase SHA-256 hex digest of the UTF-8 bytes of this
canonical JSON encoding.

```python
json.dumps({"card": card, "action": action, "revision": revision},
           sort_keys=True, separators=(',', ':'))
```

Keep the default `ensure_ascii=True` to escape non-ASCII characters. Use the
resolved absolute path for `card`. For a managed card, format its current control
revision as `rev-0001`, with at least four digits. For a card without managed
control, use the lowercase SHA-256 hex digest of its exact file bytes as the
revision. Reissue outstanding proofs signed with the former scope encoding.

The [signing vector](../../tests/fixtures/attestation-vector.json) includes the
revision, test public key and signed proof. Use its `issued_at` as the verifier
clock when checking the fixture.

Use decimal Unix seconds for `issued_at` and `expires_at`. The default signing
TTL is 30 minutes, so set `expires_at` to `issued_at + 1800` by default. The
verifier checks the signed interval `issued_at <= now < expires_at`. The nonce
is 16 bytes encoded as lowercase hexadecimal. The `card` and `chat_message_id`
fields exclude `|` and ASCII control characters U+0000 through U+001F.

Pass the proof file with `--attestation <file>` to the command for the action.

| Action | Command |
| --- | --- |
| `confirm` | `autopilot_card.py confirm <card> --words "<words>"` |
| `phase-advance` | `autopilot_card.py phase <card> <phase>` |
| `take-over` (legacy) | `autopilot_card.py take-over <card>` |
| `take-over` (managed) | `run_control.py resume <card> --expect <revision> --request-id <id> --reason "<reason>"` |

Confirmation records `attested(provider:scope:sha:ts:nonce)` and PR-only delivery.
In that record, `scope` is the action, `sha` is `scope_sha256` and `ts` is
`issued_at`. Confirmation requires a signed proof even if this provenance string
is already available. The verifier always refuses `merge`, `deploy` and
`production-change`.

The [replay ledger](../../schemas/attestation-ledger.schema.json) keys consumed
entries by nonce in `.scratch/<slug>/attestations.json`. Each new entry records
the provider, action and signed `chat_message_id`. Use the provider and message
ID to look up the original approval in a conversation record. The verifier
consumes the nonce before applying the authorized change. If recording the
change fails after consumption, retry with a fresh proof. Use
`python3 scripts/human_intent.py attestations <card> --check` to validate and read
the ledger. The check exits 0 for a valid or unused ledger and 1 for an invalid ledger.

## Trust model

The signing key lives on the operator's machine. An agent with access to the
vault holding that key can forge an attestation. The verifier binds approval to
the card, action and revision, enforces single use through the replay ledger,
and records the signed `chat_message_id` so an operator can trace the approval.
Command arguments are outside the signed scope. An attestation never unlocks
merge, deploy or production changes. `ZLOOP_ATTESTATION_REGISTRY` moves the
registry without touching the checkout, so a process that controls the verifier's
environment can point it at another registry; the registry file was already
writable in the checkout, so this widens where it can live rather than what it can
authorize.

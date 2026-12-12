# Attestation providers

The installed verifier reads the provider IDs and pinned PEM public keys in this
registry. Each JSON property maps one provider ID to its RSA public key. The
registry ships empty. Add pins here when installing a trusted provider.

```json
{}
```

Run `python3 scripts/human_intent.py providers --check` to validate the registry
and print its provider IDs. The check exits 0 for a valid registry and 1 for an
invalid registry. Verification uses the installed `/usr/bin/openssl` executable
and the plugin's existing Python requirements.

The [attestation schema](../../schemas/attestation.schema.json) defines the
detached proof. The signature is lowercase hexadecimal and uses RSA PKCS #1
v1.5 with SHA-256 over the attestation object with `signature` omitted. For that
object and the scope object, canonical JSON uses sorted keys, ASCII
escapes and no whitespace between tokens. The timestamp is integer Unix
seconds and must be in the interval `(now - 300, now]`. The nonce is 16 bytes
encoded as lowercase hexadecimal.

The proof's `sha` is the SHA-256 of the canonical scope object. It has five keys.

- `card` is the resolved absolute path of the card.
- `view` is the SHA-256 of the exact card bytes or of the canonical managed card
  view encoded as UTF-8.
- `action` is the requested scope.
- `revision` is the current managed control revision or JSON null for a legacy card.
- `target` contains the action arguments.

Pass the proof file with `--attestation <file>` to the command for the action.

| Scope | Command | Target keys |
| --- | --- | --- |
| `confirm` | `autopilot_card.py confirm <card> --words "<words>"` | `words` with whitespace collapsed and `sessions` with active session IDs in binding order. |
| `phase` | `autopilot_card.py phase <card> <phase>` | `phase` with the destination phase. Existing phase checks apply. |
| `take-over` (legacy) | `autopilot_card.py take-over <card>` | `dispatch_effort` and `review_effort`, resolved from the supplied effort flags or JSON null, and `sessions` with active session IDs in binding order. |
| `take-over` (managed) | `run_control.py resume <card> --expect <revision> --request-id <id> --reason "<reason>"` | `request_id`, `reason`, and `sessions` with the existing bindings followed by newly bound sessions. |

Confirmation records `attested(provider:scope:sha:ts:nonce)` and PR-only delivery.
The verifier refuses `merge` and `production` scopes. Merge and production keep
their existing typed authorization requirements.

The [replay ledger](../../schemas/attestation-ledger.schema.json) records consumed
nonces in `.scratch/<slug>/attestations.json`. The verifier consumes the nonce
before applying the authorized change. If recording the change fails after
consumption, retry with a fresh proof. Use
`python3 scripts/human_intent.py attestations <card> --check` to validate and read
the ledger. The check exits 0 for a valid or unused ledger and 1 for an invalid ledger.

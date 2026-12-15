# Host-wide Instruction MCP

Use a dedicated receiver account with a private home, Python 3.10+ and
a trusted plugin release. Run lifecycle commands under that account.
The agent must run as a separate user. Keep receiver files private.

## Before registration

Have the host administrator provision a restricted stdio launcher outside
the receiver home. Only this launcher can be invoked by the agent to start
the receiver. Use a fixed host service or OS-enforced identity transition.
The launcher must accept no arguments, reject environment overrides, use a
trusted working directory and forward stdin/stdout to exactly this command
running as the receiver (replace /receiver with its absolute home).

```sh
/receiver/.local/share/zloop-mcp/current/bin/python -I /receiver/.local/share/zloop-mcp/current/serve.py serve --config /receiver/.local/share/zloop-mcp/host.json
```

Do not grant the agent a shell, arbitrary interpreter arguments or direct
access to keys. The installer prints the launcher command only. It cannot
provision or validate the identity transition. Keep registration disabled
until the checks below pass.

```sh
python3 scripts/mcp_host.py install --launcher /usr/local/bin/zloop-stdio
python3 scripts/mcp_host.py doctor
python3 scripts/mcp_host.py upgrade --launcher /usr/local/bin/zloop-stdio
python3 scripts/mcp_host.py uninstall
```

Provision the host configuration below before running doctor. Install and
upgrade stage and import-test a separate runtime, then switch current
atomically. Restart clients after switching. To roll back, upgrade from the
prior trusted release. Stop clients before uninstall and apply its removal
payload. Uninstall retains configuration, keys and the ledger.

## Verify the boundary

1. As receiver, confirm doctor passes and identify an existing synthetic
   claim with a known requestId and status in the test ledger.
2. As the agent user, verify `test ! -r /private/receiver/client.key`
   and `test ! -w /usr/local/bin/zloop-stdio` succeed for the actual paths.
   Repeat for every receiver key and check that the agent cannot replace
   the launcher or change the receiver configuration.
3. As that same agent, connect an MCP client to the launcher without
   arguments. Call `instruction_status` with the known requestId. Require
   the expected status and confirm the service ran as the receiver. A
   permission error or NOT_FOUND_OR_DENIED does not establish this check.
4. Apply the verified payload once via T3’s `t3_mcp_server_update` without
   projectId. Other hosts can use the same launcher. Never register the
   private Python interpreter directly.

## Receiver configuration

Provision `~/.local/share/zloop-mcp/host.json` separately. Use absolute paths,
one protected host ledger initialized once by `instruction_adapter.initialize`,
and existing receiver pins and TLS credentials. Keep these, the installed code,
plans and drivers outside agent-writable directories. Example with placeholders follows.

```json
{
  "installationId": "mac01", "ledger": "/private/receiver/ledger",
  "host": "signer.example.test", "serverPin": "<SHA-256 of server DER>",
  "ca": "/private/receiver/ca.pem", "cert": "/private/receiver/client.pem",
  "key": "/private/receiver/client.key",
  "bindings": {
    "urn:t3:example:mac01:ezou:zloop:local": {
      "repoId": "zloop", "repo": "local:ezou/zloop",
      "origin": "git@github.com:ezoushen/zloop.git",
      "workspace": "/work/zloop", "pins": "/private/receiver/pins.json",
      "plan": "/private/receiver/read.json"
    }
  }
}
```

For 2–8 repos provide cert and key per binding. Only an explicit proof denial
allows lookup to continue on another channel. An outage or ambiguous match
stops dispatch. Only the matching channel receives consume and outcome.

Doctor loads the local CA and client certificate/key, checks the server pin
format, validates the paired audience, public key encodings, required identity
fields, roles and unsigned 32-bit counter. It reads claims, takes the receiver
lock without waiting, starts an immediate write transaction, checks both
tables with zero-row inserts and rolls back. It reports version, adapter path
and audience-to-signer mappings. CONFIG_INVALID means a local prerequisite
failed, BUSY means the receiver lock was held. This cannot prove remote
connectivity, available disk space, OS isolation or successful execution.

For a reader use a trusted plan such as
`{"text":"Read README","params":{"profile":"zloop.read/2","resource":"README.md"}}`.
Sign the same text and params with additional repo, canonical workspace, HEAD
commit and revisionSha256 of the file bytes. The receiver independently
resolves those values under the ledger lock. It records a digest and returns
no file contents. All writers to that target must coordinate with this lock.

For `zloop.plugin.install/2`, keep the install v1 fields and add workspace.
The host plan specifies text and profile. A separately provisioned absolute
`driver` path in the binding is required. Its read-only `plan` operation returns
the current install params as JSON. The receiver binds recipeSha256 to the
driver bytes and resolves the Git tree itself. Only after verified consume
does `execute` receive canonical params on stdin. The trusted driver must
recheck the source, target and offline dependencies, perform the signed steps
and restore on failure. Return JSON true, false or a SHA-256 string. No live
installer is enabled by default. Merge and deploy remain denied.

Only `instruction_receive` can dispatch. It and `instruction_status` take one
requestId. `instruction_list` takes no arguments and returns the latest 50
local claims for valid, active pairings. A broken or inactive pairing hides
only its own rows. Neither query contacts the signer. Doctor still checks
every configured pairing.
On a lost reply or CHECK_STATUS, query status and reconcile the receipt.
Never reset the ledger to retry. Tool refusals have isError and a structured
code shared with offline diagnostics. Install `requirements-mcp.txt` before
running `python3 tests/test_instruction_mcp.py`.

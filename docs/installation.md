# Installation

Requirements: Python **3.9+**, Git, Bash, and a Unix platform with `fcntl` (macOS/Linux).
Instruction v2 verification and receipt handling require **Python 3.10+**. Use that
interpreter to create the receiver's virtual environment and install `requirements.txt`.
Python 3.9 installations skip WebAuthn and retain the existing plugin workflows.
The plugin needs no other skill package: its methods ship in this tree.

This is the maintained source tree. Package-manager cache copies are deployments;
make changes here. Development symlinks expose those changes without maintaining
separate copies of skills or scripts. Avoid enabling two zloop releases in the
same session.

## Claude Code

To try the source without replacing the installed plugin:

```sh
claude --plugin-dir /absolute/path/to/zloop
```

Development installation: `zloop@zloop-dev` is enabled, with
`~/.claude/plugins/cache/zloop-dev/zloop/0.3.0` symlinked to this
workspace. Edit here, then run `/reload-plugins` in an existing Claude session to
refresh the hook inventory and skill instructions; new sessions read the current
files. No reinstall is needed. A marketplace update to another version can select a
new cache directory; relink that entry when changing the installed version. After
changing the Claude manifest, check `claude plugin list` for loading errors before
reloading zloop.

## Plugin lag

When the plugin root and the repository a session works on share a Git directory (you develop zloop with the
plugin loaded from a checkout or worktree of the same repository), the session-start hook adds one line if the plugin
root is on `main` and its `HEAD` is behind `origin/main`, and `autopilot_card.py phase <card> dispatch` and
`... pr` refuse. Both name the refresh: `git -C <plugin root> pull --ff-only`, then a new session (or `/reload-plugins` on Claude). The check reads
local refs only (`scripts/plugin_lag.py`) and never fetches, so it trusts the last fetch of `origin/main`: a stale
`origin/main` reads as up to date. A plugin root that is detached or on another branch (`pull --ff-only` would not
bring it to `origin/main`), one that is not a Git checkout, and a repository without an `origin/main` ref are not
judged.

## Codex

Codex's local catalog is `.agents/plugins/marketplace.json`:

```sh
codex plugin marketplace add /absolute/path/to/zloop
codex plugin add zloop@zloop-dev
```

The installer copies the marketplace folder into
`~/.codex/plugins/cache/zloop-dev/zloop/0.3.0`, ignored state included, and that copy
is what Codex loads: the SessionStart, PreToolUse and Stop hooks of
`hosts/codex/hooks.json`. Keep it a real copy. Codex fingerprints the installed folder to
trust its hooks and refuses a symlinked entry (`Hook failed: unsupported plugin entry
type: .../agents`), which disables every zloop hook. A hook's trust covers that
fingerprint, so a copy changed by hand reads `modified` and its hooks need review before
they run.

After each change to this checkout, install it again and rebuild the copy's Python
environment (the installer copies `.venv` without its interpreter links, and the router
and the delivery check run there), then start a new Codex session; existing
conversations keep the hooks and instructions they loaded:

```sh
codex plugin add zloop@zloop-dev
copy=~/.codex/plugins/cache/zloop-dev/zloop/0.3.0
rm -rf "$copy/.venv" && python3 -m venv "$copy/.venv" && "$copy/.venv/bin/python" -m pip install -r "$copy/requirements.txt"
```

A reinstall whose plugin files changed leaves the hooks `modified` (rebuilding `.venv`
does not): Codex runs none of them until you approve them again in a Codex session.
Check installation with
`codex plugin list --marketplace zloop-dev --json` and the
[native readers](development.md#native-checks). Also check runtime `skills/list` and
`hooks/list`: a listed installation alone does not prove that its skills or hook were
loaded. Its required presentation reference is packaged with the plugin.

Compare the installed runtime with the intended checkout before relying on a repair:

```sh
python3 /absolute/path/to/zloop/scripts/source_identity.py \
  --root ~/.codex/plugins/cache/zloop-dev/zloop/0.3.0 --compare /absolute/path/to/zloop
```

Exit 1 identifies changed, missing or unexpected runtime files. The digest excludes
local state and Python caches; worker registrations retain the executing runtime's
root and digest. This identifies files on disk, not a running extension's loaded
build or approved hooks. A new session and its native discovery checks remain required.

## OpenCode

There is no zloop OpenCode bootstrap extension
([OpenCode settings](../hosts/opencode/session.md)); OpenCode loads the shared skills
through its native discovery, and the plugin from its plugins folder supplies the host and
the plugin root and runs the yield gate, so the development installation is two links:

```sh
mkdir -p ~/.config/opencode/skills ~/.config/opencode/plugins
ln -s /absolute/path/to/zloop/skills ~/.config/opencode/skills/zloop
ln -s /absolute/path/to/zloop/hosts/opencode/plugin.js ~/.config/opencode/plugins/zloop.js
```

Keep an existing matching symlink; do not overwrite a different installation. Link
`skills/`, not the repository root, for the reason the Pi section gives: a directory
holding `SKILL.md` is one skill, and a grouping directory supplies only the ID, so the
commands stay flat under `zloop`. A top-level `*.md` at a skill source root would
itself become a skill, so the link must stay restricted to `skills/`. Retarget this
verified development symlink only when the checkout moves.

No reinstall and no service restart are needed: OpenCode watches its skill and
configuration sources, so edits here appear in a running session at its next model
step. Run `opencode reload` when a new link or skill directory does not appear, and
reserve `opencode service restart` for service troubleshooting. Confirm registration
with `opencode api skill.list`, which lists each skill with its `autoinvoke` flag: the
seven model-invocable ids (diagnose, explain, housekeeping, prototype, research, system-design, tdd) and
the ten commands, loadable only by explicit id (`@align` and the like), should be
present. The native check is
`ZLOOP_NATIVE=1 .venv/bin/python -B tests/test_cross_host.py NativeHosts`.

The server log shows `loading plugin` for `zloop.js` once the plugin link is read. This
covers model settings, skill discovery, the host line and the yield gate; OpenCode still has no native
dispatch lifecycle ([workers](../hosts/opencode/workers.md)).

## Pi

Development installation uses two symlinks to this source tree:

```sh
mkdir -p ~/.pi/agent/skills ~/.pi/agent/extensions
ln -s /absolute/path/to/zloop/skills ~/.pi/agent/skills/zloop
ln -s /absolute/path/to/zloop/hosts/pi/bootstrap.ts ~/.pi/agent/extensions/zloop.ts
```

Keep an existing matching symlink; do not overwrite a different installation. For
the earlier link to this repository's root, retarget only that verified development
symlink to `skills/`. Pi discovers skills recursively but treats a folder holding
`SKILL.md` as one skill, so a command's other docs and jobs never load as skills;
restricting the link prevents optional add-on skills elsewhere in the repository from
loading. Re-point an extension symlink that does not target `hosts/pi/bootstrap.ts`.

Run `/reload` in Pi, then `/zloop:dispatch <scope> --autofix` or
`/zloop:review walkthrough <target>`. The extension supplies the bootstrap and Pi's
session part before each turn, registers the `zloop_wake` tool, and registers
`/zloop:<name>` for each command, completing its flags and modes and sending
`/skill:<name> <args>`. With explicit
extension loading disabled, supply `host=pi` when invoking a phase instead.
Planning/review can run without delegation where the shared procedure allows it;
dispatch requires the installed `subagent` tool (pi-subagents). See the
[Pi session part](../hosts/pi/session.md).

## Runtime references

[OpenAI plugin packaging](https://developers.openai.com/plugins/build/plugins),
[Codex hooks](https://learn.chatgpt.com/docs/hooks),
[Codex subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents),
[Claude plugin reference](https://code.claude.com/docs/en/plugins-reference),
[Claude hooks](https://code.claude.com/docs/en/hooks).

## Host-wide Instruction MCP

The plugin ships one stdio receiver for all repositories on a host. Use a
trusted release and Python 3.10+ under a dedicated receiver account. Run one
command per lifecycle operation from the plugin root.

```sh
python3 scripts/mcp_host.py install
python3 scripts/mcp_host.py doctor
python3 scripts/mcp_host.py upgrade
python3 scripts/mcp_host.py uninstall
```

Install and upgrade stage the SDK in a separate environment, smoke-test imports,
then switch the current release atomically. Restart clients after switching.
Both print the same environment registration for T3's `t3_mcp_server_update`
without a project ID. Apply it once through the host's authorized integration.
Other hosts use the same command and args. Stop clients before uninstall and
apply its removal payload. The installer never edits agent settings or trust.
Uninstall removes managed releases and retains the configuration, keys and ledger.
For rollback, run upgrade from the previous trusted release.

Provision `~/.local/share/zloop-mcp/host.json` separately. Use absolute paths,
one protected host ledger initialized once by `instruction_adapter.initialize`,
and existing receiver pins and TLS credentials. Keep these, the installed code,
plans and drivers outside agent-writable directories. The following is a shape
example with placeholder credentials.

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

Doctor checks the local TLS material, public keys, audience bindings and
ledger access, and reports the plugin version and adapter path. It does not
contact the signer or prove machine isolation. A shared OS identity able to
rewrite the receiver or read its keys can bypass this boundary.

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
local claims for configured audiences. Neither query contacts the signer.
On a lost reply or CHECK_STATUS, query status and reconcile the receipt.
Never reset the ledger to retry. Tool refusals have isError and a structured
code shared with offline diagnostics. Install `requirements-mcp.txt` before
running `python3 tests/test_instruction_mcp.py`.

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
the eleven commands, loadable only by explicit id (`@align` and the like), should be
present. The native check is
`ZLOOP_NATIVE=1 .venv/bin/python -B tests/test_cross_host.py NativeHosts`.

For `opencode run`, name the installed skill in the message, for example
`opencode run "Use the installed Zloop skill @do (skill id do). Load and follow the skill in full before answering. Improve these agent instructions …"`.
A bare `@do` in CLI text can leave the model searching for the method itself.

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

The [receiver installation guide](instruction-mcp.md) covers separate OS identities,
the restricted stdio launcher, host pairing, upgrade, checks and removal.

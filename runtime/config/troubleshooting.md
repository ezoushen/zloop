# Reset and troubleshooting

Command examples below use Claude's spelling; use the corresponding setup command
on other hosts.

| Intent or problem | Action |
|---|---|
| Restore native model/thinking for an agent or job | `/zloop:setup set <agent-or-job> null` (or remove the entry to inherit a lower scope) |
| Reset only one model binding or thinking bound | `/zloop:setup reset model-definition <model>` or `thinking` |
| Use the lower-layer configuration again | Ask the skill to remove the selected profile, agent, or transport entry |
| Mask a personal pool or pin for this project | Set the project `agents.<agent>` or `jobs.<job>` entry to `null`; native defaults then apply |
| Missing `jsonschema` | Use the prepared plugin Python environment, or run the [setup steps](executors.md#manual-setup-and-inspection) |
| Legacy schema rejected (`executor_types`, `runtimes`, bare-string `thinking`, nested profiles), or a `models.json` file not read | Replace with `transports`, `models` (`bindings`, optional `roles`, bounded `thinking`), `agents`/`jobs`, and flat `profiles` |
| Named agent or provider unavailable | Exclude the failed candidate (`--excluded-candidates`) and use another allowed pool candidate; report exhaustion if none remain |
| Unsupported model, thinking, or transport | Exclude that combination; recover within the pool without approximating settings or breaking user pins |
| Settings appear ignored | Inspect with `agent_models.py --list-candidates`; active workers retain their launch settings |
| Wrong profile selected | Inspect `config_profile`/`profile_source`; `--config-profile` takes precedence over `ZLOOP_PROFILE` and the configured router |

Installation preserves existing user configuration and writes no model/thinking
presets; reload native agent definitions when they change, and note that existing
workers retain their launch settings.

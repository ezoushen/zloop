<img src="assets/zloop.svg" width="96" height="96" alt="">

# zloop

One workflow for Claude Code, Codex, Pi, OpenCode, and Antigravity: **align → refine → dispatch → review → PR**.
Procedures, agents, jobs, and scripts live in this plugin; workstream state lives in the target repo under `.scratch/<slug>/`.

## Start with `do` or `autopilot`

| Command | Use it for | Example |
|---|---|---|
| [`do`](skills/do/SKILL.md) | Everyday tasks in plain language. Loads all role principles (without extra permissions) and picks from the [method index](skills/do/methods.md); no interview, tickets, workers, or PR. Empty call suggests a next step. | `/zloop:do improve these agent instructions` |
| [`autopilot`](skills/autopilot/SKILL.md) | End-to-end delivery. One interview and run card (small changes and `--assume` skip both), then runs the full pipeline hands-off to a terminal state (`--pause` / `--take-over`). | `/zloop:autopilot add rate limiting to the API` |

```text
Goal ─┬─► do         pick methods & finish directly
      └─► autopilot  align (+ Research Pack) ─► refine ─► dispatch ─► review (proves criteria) ─► pr (lists gaps)
```

Two delivery gates run by default ([ADR 0031](docs/adr/0031-reviewers-prove-criteria-the-pr-lists-gaps.md)): a retained **Research Pack** before refinement (unresolved material questions block dependent tickets; lost evidence needs a recovery grant in the ledger) and an **independent reviewer** judging every acceptance criterion before `delivered`.

## Commands

Invoke as `/zloop:<name>` (Claude Code, Pi), `$zloop:<name>` (Codex), `@<name>` (OpenCode), or `$<name>` / shared skills in [Antigravity](docs/installation.md#antigravity) with T3 workers ([CLI example](docs/installation.md#opencode) for `opencode run`). Procedures live in `skills/<name>/SKILL.md`.

```mermaid
flowchart TB
  subgraph T1["1. Entry points"]
    direction LR
    do["do"] ~~~ autopilot["autopilot"] ~~~ remediate["remediate"]
  end
  subgraph T2["2. Delivery pipeline"]
    direction LR
    align --> refine --> dispatch --> review --> pr
  end
  subgraph T3["3. Shared methods (direct + auto-loaded)"]
    direction LR
    methods["diagnose · research · prototype · system-design · tdd · housekeeping · explain"]
  end
  subgraph T4["4. Read-only"]
    direction LR
    brief ~~~ huh
  end
  subgraph T5["5. Configuration"]
    direction LR
    setup ~~~ refresh["refresh-executors"]
  end
  autopilot --> T2
  do --> T3
  remediate --> review
  T2 --> T3
```

### 1. Entry points

| Command | Does |
|---|---|
| `do` | Choose and apply methods for a goal in plain language, with no mandatory interview, tickets, workers or PR |
| `autopilot` | Settle the goal in one interview and confirm a run card with its stop condition (a small change skips both), then refine, dispatch, review and open the PR hands-off; `--assume` to skip both at any size, recording assumptions and delivering only a PR; `--effort` for both steps, `--dispatch-effort` and `--review-effort` per step; `--take-over` mid-session, `--pause` to take control and `--take-over` to hand it back, `--auto-merge` to merge too |
| `remediate` | Find, prove and repair tautological tests, misleading comments or stale docs |

### 2. Delivery pipeline

| Command | Does |
|---|---|
| `align` | Settle the goal and constraints, then a WHAT / WHY / HOW plan |
| `refine` | Split the plan into tickets on the project's tracker or local Markdown |
| `dispatch` | Implement the tickets, inline or in builder worktrees, then review; `--autofix` adds repairs and E2E, and `--effort`, `--dispatch-effort` and `--review-effort` set how thorough the verification and review are |
| `review` | Review a branch or PR; `--effort <level>` sets how thorough it is |
| `pr` | Open the PR once review and verification evidence is current |

### 3. Shared methods

Callable directly, and the agent also loads them itself when a request matches their description:

| Command | Does |
|---|---|
| `diagnose` | Find the cause of a bug or failing check and return a reproducer |
| `research` | Build a cited Research Pack before deciding direction |
| `prototype` | Settle one design question with throwaway code and report the verdict |
| `system-design` | Choose a service architecture from workload and failure evidence, and define how to verify it |
| `tdd` | Build or fix test-first, one business rule at a time |
| `housekeeping` | Clean up task residue, update affected docs and preserve useful evidence |
| `explain` | Explain code, a design, or a branch or PR and what is proven about it, in layers |

### 4. Read-only

| Command | Does |
|---|---|
| `brief` | Report progress; `brief map` shows which command fits |
| `huh` | Alias of `explain` for "you lost me": back up and re-pitch it plainly |

### 5. Configuration

| Command | Does |
|---|---|
| `setup` | Explain or change worker, routing and decision settings |
| `refresh-executors` | Detect which models and executors this machine can run, then set up or refresh `executors.json` from that |

## Concepts

```text
Orchestrator ──► Workers (builder · reviewer · verifier · researcher)
     ▲                    │
     │ hooks/guards       ▼
     └────────── State (.scratch/<slug> · Tracker · Git · executors.json)
```

| Concept | Rule |
|---|---|
| **Vocabulary** | [GLOSSARY.md](GLOSSARY.md) and routing's glossary ([GLOSSARY-MAP.md](GLOSSARY-MAP.md)) define each term once with its avoided words. |
| **Mandate & ledger** | The user owns goals, principles, constraints, and reserved decisions. The agent makes reversible choices inside that mandate, logging consequential ones in `.scratch/<slug>/ledger.md` for veto. `align` writes `alignment.md`. |
| **Tracker** | The configured tracker (Linear, GitHub, …) is authoritative; `.scratch/<slug>/issues/` is the local fallback. |
| **Workers** | One orchestrator owns scheduling, worktrees, and integration. Each worker gets one agent file (`builder`, `reviewer`, `verifier`, or `researcher`) and one job file, with no nested teams. |
| **Evidence & review** | `.scratch/<slug>/reports/` holds check output and verdicts. Review checks direction → scope → implementation; `--autofix` repairs findings and runs E2E. Comments stay local unless `--comments confirm` or `post` is passed. Code comments, API docs, and [tautological tests](standards/kinds/tautological-tests.md) are hard gates. |
| **Routing** | Antigravity requires T3 routes. `setup` configures each agent's transport (`subagent`, `herdr`, `t3`, `orca`), model, thinking, pools, roles, and routers ([configuring workers](docs/configuration.md)). |
| **Hooks** | SessionStart loads `bootstrap.md` and the host session part. PreToolUse checks model/job inputs in Claude (`hooks/agent_model.py`), lints `gh pr create\|edit` bodies (`hooks/pr_body.py`), restricts read-only subagent writes in Claude and Codex (`hooks/read_only_writes.py`), and checks managed launch packets (`hooks/managed_launch.py`). Stop holds sessions while workers or unregistered Herdr launches are live (`hooks/yield_gate.py`, `hooks/herdr_launch.py`; OpenCode's `hosts/opencode/plugin.js` logs Herdr launches and prompts on hold). Native permissions apply; no Git blocklist. |

## Layout

| Path | Owns |
|---|---|
| `skills/<skill>/` | One folder per skill: `SKILL.md`, supporting docs, and `jobs/` |
| `bootstrap.md` | Session rules read first on every host, plus the cross-owner triggers table |
| `agents/` | `builder`, `reviewer`, `verifier`, and `researcher` definitions |
| `standards/` | Engineering judgment, TDD, module design, PRs, code comments, docs, and remediation kinds |
| `hosts/claude/`, `hosts/codex/`, `hosts/pi/`, `hosts/opencode/`, `hosts/antigravity/` | Per-host session and worker parts, OpenCode plugin, and Antigravity T3 routing |
| `hooks.json` | Antigravity root hooks; Claude reads `hooks/hooks.json`, Codex reads `hosts/codex/hooks.json` |
| `hosts/herdr.md`, `hosts/t3.md`, `hosts/orca.md`, `hosts/executors/` | Herdr, T3 Code, and Orca guidance, and the native sub-agent executor |
| `runtime/interview/`, `board/`, `workers/`, `checks/`, `routing/`, `resources/`, `decisions/`, `config/`, `ask/`, `domain/` | Shared one-read modules for interviews, boards, workers, checks, routing, resources, decisions, config, user questions, and glossary/ADRs |
| `scripts/`, `hooks/`, `schemas/` | Scheduler, routing resolver, checks, hooks, and JSON schemas |
| `benchmarks/` | Decision calibration examples and the [test cost benchmark](benchmarks/README.md) |

## Architecture

Links and script/hook imports point strictly downward:

```text
Hooks + bootstrap
       │
       ▼
Skills (brief, huh → do → autopilot → dispatch, remediate → pr → review → housekeeping → align, refine, setup → refresh-executors → shared methods)
       │
       ▼
Agents → Standards → Hosts → Runtime
```

Exact order: `bootstrap.md` and hooks → `skills/<command>/` (ending in `diagnose, research, prototype, explain, system-design and tdd`) → `agents/` → `standards/` → `hosts/` → `runtime/` (interview, board, workers, checks, routing, resources, decisions, config, ask, domain). Only skills face the user, and nothing below the skills links one. Enforced by `.agents/skills/writing-agent-docs/architecture.json`; see [extend the architecture](.agents/skills/writing-agent-docs/SKILL.md#extend-the-architecture) to add a module.

## Docs

- [Installation](docs/installation.md): requirements and Claude, Codex, Pi, OpenCode, and Antigravity setups.
- [Configuring workers](docs/configuration.md): transports, models, pools, routers, and decisions.
- [Development](docs/development.md): binding ADRs, test suite, Git hooks, native checks, and rehearsals.
- [Principles](docs/principles.md) and [Goals](docs/goals.md): tie-breaking priorities and measurable targets.
- [Tools](docs/tools.md): usage/spend reports and the local Markdown board scheduler.

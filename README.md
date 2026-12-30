<img src="assets/zloop.svg" width="96" height="96" alt="">

# zloop

One workflow for Claude Code, Codex, Pi, OpenCode and Antigravity: **align → refine → dispatch → review → PR**.
The plugin holds the procedures, agents, jobs and scripts; each workstream's state lives in
the target repository under `.scratch/<slug>/`.

## Start with a goal

Use [do](skills/do/SKILL.md) when you know the outcome but don't know which command
to use. For example, `/zloop:do improve these agent instructions` selects the
writing practices, edits the instructions and checks the result. Ask for a
critique instead if you only want feedback.

Each invocation reads the engineering principles and those of the builder,
researcher, reviewer and verifier. It then chooses from the [method index](skills/do/methods.md).
Reading a role's principles grants no extra permissions. Running `do` without a
goal suggests a next step and waits for your choice.

Both evidence gates are on by default. Before refinement, retain a Research Pack.
One primary observation and a bounded decision can suffice for small work.
An unresolved material question blocks dependent tickets. For lost evidence, record
the owner's single-use recovery grant and reason in the ledger. Before delivery, a
reviewer who did not write the change judges every acceptance criterion. The pull
request opens with the unproven ones listed, and the run is delivered once all are
proven. See [ADR 0031](docs/adr/0031-reviewers-prove-criteria-the-pr-lists-gaps.md).

Use `brief map` to explore the commands or `autopilot` to run the delivery workflow.

## Commands

Type `/zloop:<name>` in Claude Code and Pi, `$zloop:<name>` in Codex, or
select `@<name>` in OpenCode. In [Antigravity](docs/installation.md#antigravity), use the shared
skills with T3 workers. For `opencode run`, see the
[explicit invocation example](docs/installation.md#opencode).
Each command's procedure lives in `skills/<name>/SKILL.md`.

| Command | Does |
|---|---|
| `do` | Choose and apply methods for a goal in plain language |
| `align` | Settle the goal and constraints, then a WHAT / WHY / HOW plan |
| `refine` | Split the plan into tickets on the project's tracker or local Markdown |
| `dispatch` | Implement the tickets, inline or in builder worktrees, then review; `--autofix` adds repairs and E2E, and `--effort`, `--dispatch-effort` and `--review-effort` set how thorough the verification and review are |
| `review` | Review a branch or PR; `--effort <level>` sets how thorough it is |
| `pr` | Open the PR once review and verification evidence is current |
| `autopilot` | Settle the goal in one interview and confirm a run card with its stop condition (a small change skips both), then refine, dispatch, review and open the PR hands-off; `--assume` to skip both at any size, recording assumptions and delivering only a PR; `--effort` for both steps, `--dispatch-effort` and `--review-effort` per step; `--take-over` mid-session, `--pause` to take control and `--take-over` to hand it back, `--auto-merge` to merge too |
| `remediate` | Find, prove and repair tautological tests, misleading comments or stale docs |
| `setup` | Explain or change worker, routing and decision settings |
| `refresh-executors` | Detect which models and executors this machine can run, then set up or refresh `executors.json` from that |
| `brief` | Report progress; `brief map` shows which command fits |
| `huh` | Alias of `explain` for "you lost me": back up and re-pitch it plainly |
| `diagnose` | Find the cause of a bug or failing check and return a reproducer |
| `research` | Build a cited Research Pack before deciding direction |
| `prototype` | Settle one design question with throwaway code and report the verdict |
| `explain` | Explain code, a design, or a branch or PR and what is proven about it, in layers |
| `system-design` | Choose a service architecture from workload and failure evidence, and define how to verify it |
| `tdd` | Build or fix test-first, one business rule at a time |
| `housekeeping` | Clean up task residue, update affected docs and preserve useful evidence |

You can invoke all 19 skills directly. For the last seven, from `diagnose` through
`housekeeping`, the agent also loads them itself when a request matches their description.

## Concepts

- **One vocabulary.** [GLOSSARY.md](GLOSSARY.md), with routing's terms in the glossary its [map](GLOSSARY-MAP.md) lists, defines each concept once, with the
  word to avoid where a drifted name exists, and every command, agent and host uses
  those names.
- **Mandate and ledger.** The user owns the goal, principles, constraints and any
  decision they reserve. Inside that mandate the agent investigates facts and makes
  reversible choices itself, asking only about material forks. Consequential
  decisions go in `.scratch/<slug>/ledger.md` with their hinge, so the user can veto
  them without approving each one. `align` writes the plan to `alignment.md`.
- **Tickets on the project's tracker.** The configured tracker (Linear, GitHub, …) is
  the authority for work items; local Markdown under `.scratch/<slug>/issues/` is the
  fallback. Existing project conventions take precedence.
- **One orchestrator, bounded worker roles.** The orchestrator owns scheduling, worktrees,
  integration and board updates. Each assignment goes to one worker, which gets an
  agent file (builder, reviewer, verifier or researcher: permissions and principles) and a job file
  (inputs, finish line, return). Workers do not create nested teams.
- **Evidence, not claims.** Reports in `.scratch/<slug>/reports/` hold check output and
  decisions. Review reconciles that evidence; `--autofix` repairs in-scope findings
  and runs applicable E2E. `pr` only publishes once review and E2E evidence is current.
- **Layered review.** Direction (WHY / WHAT / HOW), then scope, then implementation;
  an unresolved upstream decision pauses only the review that depends on it. Comments
  stay local drafts unless `--comments confirm` or `post` is given. Code comments and
  API docs are contracts, so their correctness is a hard gate, and every added test
  is checked for being [tautological](standards/kinds/tautological-tests.md).
- **Workers and routing.** Antigravity needs configured T3 routes. `setup` chooses each agent's
  executor (native sub-agent, Herdr, T3 Code, or Orca), model, thinking level, pools, roles,
  and routers; see [configuring workers](docs/configuration.md).
- **Hooks.** SessionStart loads `bootstrap.md` and the host's session part. In Claude,
  PreToolUse checks require each Agent call to name a model and carry its job's inputs
  (`hooks/agent_model.py`), let `gh pr create|edit` publish only a linted body
  (`hooks/pr_body.py`) and keep a read-only subagent's writes in the checkouts to its
  reports and assigned worktree (`hooks/read_only_writes.py`); a Stop check keeps the session alive while a worker could
  finish unseen or a Herdr worker it launched is unregistered (`hooks/yield_gate.py`, fed
  by `hooks/herdr_launch.py`, which logs each `herdr agent start`; Pi, Codex and Antigravity apply the
  same gate; OpenCode's plugin, `hosts/opencode/plugin.js`, sends the hold as a prompt once the turn ends). There is
  no Git command blocklist; native permissions apply.

## Layout

| Path | Owns |
|---|---|
| `skills/<skill>/` | One folder per skill: its procedure in `SKILL.md`, its other docs and its job files (`jobs/`) |
| `bootstrap.md` | Session rules every host reads first, with the triggers table for rules that fire outside their owner |
| `agents/` | The builder, reviewer, verifier and researcher agents; Claude loads them natively |
| `standards/` | What good looks like: engineering judgment, test-first development, module design, PR descriptions, code comments, documentation and the remediation kinds |
| `hosts/claude/`, `hosts/codex/`, `hosts/pi/`, `hosts/opencode/`, `hosts/antigravity/` | Each host's session part and worker part, including OpenCode's plugin and Antigravity's T3 routing |
| `hooks.json` | Antigravity's SessionStart and Stop hooks at the plugin root. Claude reads `hooks/hooks.json` |
| `hosts/herdr.md`, `hosts/t3.md`, `hosts/orca.md`, `hosts/executors/` | Herdr, T3 Code, and Orca guidance and native sub-agent executor |
| `runtime/interview/`, `board/`, `workers/`, `checks/`, `routing/`, `resources/`, `decisions/`, `config/`, `ask/`, `domain/` | Shared docs commands and agents read, each small enough for one read: the interview (authority, question filter, ledger record) and board procedures no command owns, then worker, check, routing, resource and decision rules; `config/` holds the configuration format; `ask/` how to ask the user and re-pitch what lost them; `domain/` the glossary and ADR rules |
| `scripts/`, `hooks/`, `schemas/` | Scheduler, resolution, checks and hooks; configuration and decision contracts |
| `benchmarks/` | Synthetic decision calibration examples and the [test cost benchmark](benchmarks/README.md) |

## Architecture

The Markdown is layered so a reader follows links in one direction. Hooks and
`bootstrap.md` sit on top: the session-start hook injects the bootstrap's path, so docs name
it instead of linking it. Below them come the skills, what the user types or the agent loads
(`skills/<command>/`: brief and huh; do; autopilot; dispatch and remediate; pr; review; housekeeping; align,
refine and setup; refresh-executors; diagnose, research, prototype, explain, system-design and tdd). Under them sit the internal
layers, `agents/`, `standards/`, `hosts/` and the `runtime/` modules
(interview, board, workers, checks, routing, resources, decisions, config, ask, domain), and
nothing below the skills links one. A doc links only its own module or a lower one, so a
skill may read a lower skill's procedure but never a sibling's or a higher one's, and no two
modules depend on each other. A doc path named in prose or
code counts as a dependency, and `scripts/` and `hooks/` import under the same order.
`.agents/skills/writing-agent-docs/architecture.json` records the order; the doc checker
enforces it on every commit and push, and in Claude Code after every edit. To add a host,
executor, agent, job, kind, standard, runtime module or command, follow
[extend the architecture](.agents/skills/writing-agent-docs/SKILL.md#extend-the-architecture).

## Install and develop

- [Installation](docs/installation.md): requirements and the Claude, Codex, Pi, OpenCode and Antigravity setups.
- [Configuring workers](docs/configuration.md): executors, models, pools, routers and decisions.
- [Development](docs/development.md): the binding decisions, the suite, Git hooks, native checks and rehearsals.
- [Tools](docs/tools.md): the usage and spend reports and the local Markdown board's scheduler.

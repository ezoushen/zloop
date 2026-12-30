import { execFile } from "node:child_process";
import { realpathSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

const run = promisify(execFile);
const root = resolve(dirname(realpathSync(fileURLToPath(import.meta.url))), "../..");

// The host and the plugin root, as the Claude and Codex SessionStart hooks and Pi's extension supply them. OpenCode's read
// tool does not follow the skill's `../../bootstrap.md` through the symlinked install, so the skills reach their
// bootstrap by these absolute paths.
const HOST = `zloop host: opencode. When using a zloop skill, first read ${root}/bootstrap.md and ${root}/hosts/opencode/session.md. `
  + `Plugin root: ${root}. Load only this host session part; pass its absolute path, the agent file and the job file to workers.`;

// The yield gate's check for one session: its gaps, whether to hold the stop, and the hold's message, as the Stop hooks
// word it.
async function check(cwd, session) {
  const { stdout } = await run("python3", [`${root}/hooks/yield_gate.py`, "stop", cwd, session], { timeout: 20000 });
  return JSON.parse(stdout);
}

// A subagent is never held, so its launches go under its root session, whose stop answers for them.
async function rootSession(ctx, sessionID) {
  let info = await ctx.session.get({ sessionID });
  for (const seen = new Set([info.id]); info.parentID && !seen.has(info.parentID); seen.add(info.id)) {
    info = await ctx.session.get({ sessionID: info.parentID });
  }
  return info;
}

// Claim a managed run's T3 worker launch before it runs, or refuse it by throwing, as the PreToolUse hooks deny it on
// Claude and Codex. OpenCode names an MCP tool `<server>_<tool>`.
async function claim(ctx, { tool, sessionID, id, input }) {
  const name = /(?:^|_|\.)(delegate_task|t3_thread_launch)$/.exec(tool)?.[1]
    ?? (tool === "shell" && /\bthread\s+start\b/.test(input?.command ?? "") ? "shell" : null);
  if (!name) return;
  let verdict;
  try {
    const info = await rootSession(ctx, sessionID);
    const checker = run("python3", [`${root}/hooks/managed_launch.py`, "check"], { timeout: 10000 });
    checker.child.stdin.on("error", () => {});
    checker.child.stdin.end(JSON.stringify({ tool_name: name, tool_input: input, tool_call_id: id,
      cwd: info.location.directory, session_id: info.id }));
    verdict = JSON.parse((await checker).stdout);
  } catch (error) {
    throw new Error(`Could not check managed dispatch: ${error.message}`);
  }
  if (verdict.block) throw new Error(verdict.reason);
}

// The events that end a session's turn, one per busy period.
const ENDS = new Set(["session.execution.succeeded", "session.execution.failed", "session.execution.interrupted"]);

// OpenCode has no hook that can refuse a stop, so the gate acts once a root session's turn has succeeded: while the check
// says to hold, it sends the hold's message as a new prompt in that session. The check bounds its repeats of the same gaps, except required ones, which hold until cleared, and when it
// gives up says so once, which is sent the same way.
export default {
  id: "zloop",
  setup: async (ctx) => {
    // Registered first: a setup that cannot register it fails before the gate's loop starts.
    // OpenCode sets the plugin up once per directory and every setup's hook sees every session's model calls: the line
    // goes in once.
    const context = await ctx.session.hook("context", (event) => {
      if (!event.system.some((part) => part.text === HOST)) event.system.push({ type: "text", text: HOST });
    });
    const stop = new AbortController();
    // When each held session's hold was admitted, and by which setup: a turn end published before then is an older turn
    // the hold already covers, and the end of the turn it starts is checked like any other. Shared by the plugin's
    // setups for every directory, so a session moved while held keeps its hold.
    const held = (globalThis[Symbol.for("zloop.opencode.held")] ??= new Map());
    // The sessions whose last check could not run: such a check holds once.
    const failed = (globalThis[Symbol.for("zloop.opencode.failed")] ??= new Set());
    const hold = (sessionID, at, claimed) => held.set(sessionID, { at, by: stop, claimed });
    // A setup releases only its own claim: another setup may hold the session by now.
    const release = (sessionID) => held.get(sessionID)?.by === stop && held.delete(sessionID);
    void (async () => {
      for await (const event of ctx.event.subscribe({ signal: stop.signal })) {
        if (!ENDS.has(event.type)) continue;
        const sessionID = event.data.sessionID;
        let info;
        try {
          info = await ctx.session.get({ sessionID });
        } catch {
          continue;  // The session is gone: there is no turn left to hold.
        }
        if (stop.signal.aborted) break;  // Replaced while it looked: the replacement answers from here.
        // OpenCode sets the plugin up once per directory and sends each every session's events: only the session's own
        // directory answers for it.
        if (resolve(info.location.directory) !== resolve(ctx.location.directory)) continue;
        const entry = held.get(sessionID);
        // A turn end newer than the one a setup is still checking is checked in its own right.
        if (entry && !(entry.at === Infinity && (event.created ?? Infinity) > entry.claimed)) {
          if (entry.at === Infinity || (event.created ?? Infinity) < entry.at) {
            if ((event.created ?? Infinity) >= entry.at) held.delete(sessionID);
            continue;
          }
          held.delete(sessionID);  // The held turn's own end.
        }
        // A subagent's child session is not held for its parent's gaps; the parent's own turn end answers for them.
        if (event.type !== "session.execution.succeeded" || info.parentID || process.env.ZLOOP_YIELD_HOOK === "off") {
          continue;
        }
        hold(sessionID, Infinity, event.created);  // Claimed while checked, so a setup it moves to skips this turn end.
        let gate;
        try {
          gate = await check(info.location.directory, sessionID);
          failed.delete(sessionID);
        } catch (error) {  // A broken check never passes silently, but holds once.
          gate = {
            hold: !failed.has(sessionID),
            reason: `Stopping now leaves these gaps:\n- could not check workers: ${error.message.trim()}\n`
              + "A check that could not run clears when it runs again: retry once it can, or run with "
              + "`ZLOOP_YIELD_HOOK=off` for this stop.",
          };
          failed.add(sessionID);
        }
        // On a hold, the reason; once the gate gives up, its notice of that as a last prompt (the prompt call has no
        // `noReply`), whose turn the check then lets through.
        const text = gate.hold ? gate.reason : gate.notice;
        if (stop.signal.aborted || !text) {
          release(sessionID);
          continue;
        }
        try {
          const sent = Date.now();
          const message = await ctx.session.prompt({ sessionID, text });
          // A setup replaced meanwhile records nothing: its replacement checks the held turn again.
          if (stop.signal.aborted) release(sessionID);
          else hold(sessionID, message?.time?.created ?? sent);
        } catch {
          release(sessionID);  // The session or server is gone: there is no turn left to hold.
        }
      }
    })();

    // Before a tool runs: claim or refuse a managed T3 launch, and log each Herdr agent launch for the gate, as the
    // PreToolUse hooks do on Claude and Codex.
    const launches = await ctx.tool.hook("execute.before", async (event) => {
      await claim(ctx, event);
      const { tool, sessionID, input } = event;
      const command = input?.command;
      if (tool !== "shell" || !command?.includes("herdr")) return;  // The logger finds each launch, however written.
      try {
        const info = await rootSession(ctx, sessionID);
        const logger = run("python3", [`${root}/hooks/herdr_launch.py`], { timeout: 10000 });
        logger.child.stdin.on("error", () => {});  // A logger that exits early must not take the server down.
        logger.child.stdin.end(JSON.stringify({ tool_input: { command }, cwd: info.location.directory, session_id: info.id }));
        await logger;
      } catch {
        // The launch goes unlogged; the stop check still lists live agents nobody registered.
      }
    });
    return async () => {
      stop.abort();
      // The turns this setup held may end unseen once it is gone, so its replacement checks them again.
      for (const sessionID of held.keys()) release(sessionID);
      await launches.dispose();
      await context.dispose();
    };
  },
};

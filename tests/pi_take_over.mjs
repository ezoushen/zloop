import bootstrap from "../hosts/pi/bootstrap.ts";

const handlers = new Map();
bootstrap({ on: (name, handler) => handlers.set(name, handler), registerTool() {}, registerCommand() {}, registerShortcut() {} });
const ctx = { cwd: process.cwd(), sessionManager: { getSessionId: () => "current" } };
// Pi 1.10 always passes the prompt sections, so the extension takes its sections branch.
const start = await handlers.get("before_agent_start")(
  { prompt: process.argv[2], systemPrompt: "", systemPromptOptions: { sections: {} } }, ctx);
const stop = await handlers.get("agent_before_settle")({ outcome: "completed" }, ctx);
console.log(JSON.stringify({ message: start?.message?.content ?? "", hold: !!stop?.continue, reason: stop?.entries[0].content }));

#!/usr/bin/env python3
"""The OpenCode plugin holds an orchestrator that stops with a yield-gate gap and logs its Herdr launches."""
import json
import shutil
import subprocess
import unittest

import support
from test_dispatch_state import DispatchFixture

# Loads the real plugin with a one-session stand-in context and makes each tool call through its hook.
LAUNCH = '''
const [plugin, repo, calls] = process.argv.slice(1);
const hooks = {};
const stop = await (await import(plugin)).default.setup({
  location: { directory: repo },
  event: { subscribe: () => (async function* () {})() },
  session: { hook: async () => ({ dispose() {} }),
    get: async ({ sessionID }) => ({ id: sessionID, location: { directory: repo },
      parentID: sessionID === "ses_kid" ? "host-1" : undefined }) },
  tool: { hook: async (name, run) => (hooks[name] = run, { dispose() {} }) },
});
const refused = [];
for (const call of JSON.parse(calls)) {
  try { await hooks["execute.before"](call); refused.push(null); } catch (error) { refused.push(error.message); }
}
await stop();
console.log(JSON.stringify(refused));
'''


class OpenCodePlugin(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node runs the OpenCode plugin')
    def test_the_plugin_holds_once_per_stop_skips_children_fails_closed_and_logs_launches(self):
        run = subprocess.run(['node', str(support.ROOT / 'tests/test_opencode_plugin.mjs')], capture_output=True,
                             text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn('OpenCode yield gate plugin: ok', run.stdout)


class OpenCodeManagedLaunch(DispatchFixture, unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node runs the OpenCode plugin')
    def test_the_plugin_claims_a_managed_t3_launch_and_refuses_an_unrouted_one(self):
        probes = self.t3_routes()
        target = dict(providerInstanceId='codex', model='sol')
        start = f"t3 thread start {self.repo} '{probes['b']}' --provider codex --model sol --worktree main"
        calls = [dict(tool=tool, sessionID=session, id=call, input=data) for tool, session, call, data in (
            ('t3-code_delegate_task', 'host-1', 'call-0', dict(task='unrouted')),
            ('t3-code_delegate_task', 'ses_kid', 'call-1', dict(task=probes['a'], isolation='worktree', target=target)),
            ('shell', 'host-1', 'call-2', dict(command=start)))]
        ran = subprocess.run(['node', '--input-type=module', '-e', LAUNCH, str(support.ROOT / 'hosts/opencode/plugin.js'),
                              str(self.repo), json.dumps(calls)], capture_output=True, text=True, timeout=60)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        refused = json.loads(ran.stdout)
        self.assertIn('dispatch_card:', refused[0] or '')
        self.assertEqual(refused[1:], [None, None])
        for item in self.items:
            self.assert_registers_claimed(item)


if __name__ == '__main__':
    unittest.main()

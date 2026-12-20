"""Reconstruct the two retained verifier attempts without fetching historical Git objects."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
import research_pack as pack


class Rehearsal(unittest.TestCase):
    def test_retained_transition(self):
        trace = json.loads((ROOT/'docs/rehearsals/research/observations.json').read_text())['takeover']
        pins = ['95f9553f5f55430e613f97c09c314e4a01b0d809','009940f89334d36185fd1419dcd0e394436dbbd0']
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)/'takeover'
            for index, head in enumerate(pins):
                attempt = trace['attempts'][index]
                item, = attempt['items']
                self.assertEqual([attempt['base'], attempt['head'], item['source']], [head]*3)
                inputs = trace['inputs'][index]
                self.assertEqual(set(inputs), {'scripts/human_intent.py','scripts/run_control.py','fixture'})
                self.assertEqual(sorted(inputs.values()), attempt['environment']['input_digests'])
                path = root/'reports/evidence/research'/attempt['attempt']/head
                path.mkdir(parents=True)
                result = pack.canonical(trace[item['evidence_id']])
                self.assertNotIn(hashlib.sha256(result).hexdigest(), inputs.values())
                (path/'result.json').write_bytes(result)
                (path/'evidence.json').write_bytes(pack.canonical(attempt))
                (path/'finding.json').write_bytes(pack.canonical(trace['findings'][index]))
                expected = trace['after' if index else 'before']
                pack.append(root/'ledger.md', expected['decisions' if index else 'unknowns'][0])
                (root/'alignment.md').write_bytes(pack.canonical(dict(
                    outcome='takeover',decision_ids=['D1'],tickets=['takeover'])))
                self.assertEqual(pack.canonical(pack.build(root, head)), pack.canonical(expected))
                self.assertEqual(expected['outcomes'][0]['state'], 'ready' if index else 'blocked')


if __name__ == '__main__':
    unittest.main()

"""Unsigned vectors produced independently with ECMAScript JSON.stringify and sorted UTF-16 keys."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import instruction_v2 as wire

FIXTURES = Path(__file__).parent / 'fixtures' / 'instruction-v2'


class Vectors(unittest.TestCase):
    def test_vectors(self):
        for name in ('free', 'unicode', 'reinstall'):
            data = wire.parse((FIXTURES / f'{name}.json').read_bytes())
            instruction = data['instruction']
            wire.validate(instruction)
            self.assertEqual(wire.message('instruction/v2', {k: v for k, v in instruction.items() if k != 'digest'}),
                             b'instruction/v2\0' + data['canonical'].encode())
            self.assertEqual(wire.challenge(data['context']).hex(), data['challenge'])
            self.assertFalse(wire.ENVELOPE.is_valid(instruction))

    def test_strict_input(self):
        for raw in (b'{"a":1,"a":2}', b'{"a":1.0}', b'NaN', b'9007199254740992', b'"\\ud800"', b'"\xff"'):
            with self.assertRaises(ValueError):
                wire.parse(raw)

    def test_scope(self):
        instruction = wire.parse((FIXTURES / 'reinstall.json').read_bytes())['instruction']

        def mutate(obj):
            for key, old in (obj.items() if isinstance(obj, dict) else enumerate(obj)):
                if isinstance(old, (dict, list)):
                    mutate(old)
                else:
                    obj[key] = old + (' ' if isinstance(old, str) else 1)
                    with self.assertRaises(ValueError):
                        wire.validate(instruction)
                    obj[key] = old

        mutate(instruction)
        for patch in ({'version': 1}, {'action': 'inspect'}, {'expiresAt': instruction['issuedAt'] + 301},
                      {'audience': 'urn:t3:example:*'}, {'proposer': 'owner'}, {'text': '字' * 90000}):
            bad = instruction | patch
            bad['digest'] = wire.digest(bad)
            with self.assertRaises(ValueError):
                wire.validate(bad)


if __name__ == '__main__':
    unittest.main()

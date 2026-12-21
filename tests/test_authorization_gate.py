"""Exercise confirm --authorize through the CLI with only the service replaced."""
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import test_external_authorization as fixtures
import external_authorization
import state_files


class AuthorizationGate(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        env = patch.dict(os.environ, HOME=home.name, XDG_CONFIG_HOME=home.name)
        env.start()
        self.addCleanup(env.stop)
        guard = patch.object(external_authorization.authorizer_transport, 'Service',
                             side_effect=AssertionError('real transport forbidden'))
        guard.start()
        self.addCleanup(guard.stop)
        self.gate = fixtures.ExternalAuthorization()
        self.addCleanup(self.gate.doCleanups)
        self.gate.setUp()
        self.service = self.gate.service
        self.before = self.gate.card.read_bytes()
        self.fields = self.gate.fields()
        self.request = '1'.zfill(32)
        self.gate.assert_blocked(self.gate.confirm(), self.before, self.request)
        self.assertEqual(self.service.opened, [(self.fields, external_authorization.MAX_TTL)])
        self.service.answer = dict(fixtures.APPROVED)

    def blocked(self, reason):
        self.gate.assert_blocked(self.gate.confirm(), self.before, reason)
        self.assertEqual(self.service.asked, [(self.request, self.fields)])
        self.assertNotEqual(self.gate.requests()[self.request]['status'], 'consumed')

    def test_pending_without_approval(self):
        self.service.answer = dict(fixtures.APPROVED, decision='pending')
        self.blocked('pending')

    def test_wrong_action(self):
        self.service.records[self.request]['action'] = 'take-over'
        self.blocked('mismatch')

    def test_wrong_run(self):
        self.service.records[self.request]['zloop_run'] = 'other-run'
        self.blocked('mismatch')

    def test_wrong_card_version(self):
        self.service.records[self.request]['revision'] = '0' * 64
        self.blocked('mismatch')

    def test_extended_lifetime_is_rejected_before_decision(self):
        record = json.loads(self.gate.record.read_bytes())
        entry = record['requests'][self.request]
        entry['expires_at'] = entry['issued_at'] + external_authorization.MAX_TTL + 1
        self.gate.record.write_text(json.dumps(record))
        self.gate.assert_blocked(self.gate.confirm(), self.before, 'invalid authorization request record')
        self.assertEqual(self.service.asked, [])

    def test_expired_during_decision(self):
        expires = self.gate.requests()[self.request]['expires_at']
        with patch.object(external_authorization.time, 'time', return_value=expires - 1) as clock:
            self.service.on_decision = lambda: setattr(clock, 'return_value', expires)
            self.blocked('expired')

    def test_consumed_on_first_poll(self):
        self.service.answer['decision'] = 'consumed'
        self.blocked('consumed')

    def test_bot_message(self):
        self.service.answer['origin'] = 'bot-message'
        self.blocked('account-only')

    def test_approval_advances_once(self):
        code, _, err = self.gate.confirm()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.service.asked, [(self.request, self.fields)])
        fields = state_files.state_fields(self.gate.card.read_text())
        self.assertTrue(fields['confirmed'].endswith(f' "{fixtures.WORDS}"'))
        self.assertEqual(fields['delivery'], 'pr-only')
        self.assertEqual(self.gate.requests()[self.request]['status'], 'consumed')

        # Restore the exact card revision so only the replay checks can prevent reuse.
        self.gate.card.write_bytes(self.before)
        self.service.ids = [self.request]
        self.gate.assert_blocked(self.gate.confirm(), self.before, 'already used')
        self.gate.assert_blocked(self.gate.confirm(), self.before, '3'.zfill(32))
        self.gate.assert_blocked(self.gate.confirm(), self.before, 'already authorized')


if __name__ == '__main__':
    unittest.main()

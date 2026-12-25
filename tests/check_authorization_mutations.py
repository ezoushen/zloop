"""Run with python tests/check_authorization_mutations.py. Mutate only in-memory gate code."""
import inspect
import unittest
from unittest.mock import patch

from test_authorization_gate import AuthorizationGate
from test_relayed_message import RelayedMessage
import external_authorization


def check(case, old, new, expected='0 != 2', gate='authorized', suite=AuthorizationGate):
    source = inspect.getsource(getattr(external_authorization, gate))
    if source.count(old) != 1:
        raise AssertionError(f'expected one mutation site for {old!r}')
    namespace = {}
    exec(source.replace(old, new), vars(external_authorization), namespace)
    with patch.object(external_authorization, gate, namespace[gate]):
        result = suite('test_' + case).run()
    if result.errors or not result.failures or expected not in result.failures[0][1]:
        raise AssertionError(f'{case} did not catch the mutation: {result.errors or result.failures}')
    print(f'killed: {case} ({old} -> {new})')


if __name__ == '__main__':
    patch.object(external_authorization.authorizer_transport, 'Service',
                 side_effect=AssertionError('real transport forbidden')).start()
    baseline = unittest.TextTestRunner().run(unittest.defaultTestLoader.loadTestsFromTestCase(AuthorizationGate))
    if not baseline.wasSuccessful():
        raise SystemExit(1)
    check('approval_advances_once', "answer.get('origin') != ORIGIN", 'True', '2 != 0')
    check('pending_without_approval', "if kind == 'pending':", 'if False:')
    for case, wrong in [('wrong_action', "action='take-over'"), ('wrong_run', "zloop_run='other-run'"),
                        ('wrong_card_version', "revision='0' * 64")]:
        check(case, 'ask(service.decision, request, fields)', f'ask(service.decision, request, dict(fields, {wrong}))')
    check('expired_during_decision', "if now < entry['expires_at']:", 'if True:')
    check('consumed_on_first_poll', 'if kind in REFUSE:', "if kind in REFUSE and kind != 'consumed':")
    check('bot_message', "answer.get('origin') != ORIGIN", 'False')
    check('approval_advances_once', "if any(other['statement'] == statement for other in requests.values()):",
          'if False:')
    for case, old, new, gate in (
            ('a_message_the_owner_did_not_send_is_refused', "receipt.get('origin') != ORIGIN", 'False', 'sent_at'),
            ('a_message_the_owner_did_not_send_is_refused', 'not created <= now < expires', 'False', 'sent_at'),
            ('a_message_counts_only_after_the_request_it_answers', 'if created <= min(', 'if created < 0 * min(',
             'answer_with'),
            ('a_message_stays_spent_when_the_state_folder_moves', "if any(other['statement'] == statement",
             'if any(False', 'answer_with'),
            ('another_checkout_cannot_spend_the_message_again', "open(spent / statement, 'x')",
             "open(spent / statement, 'w')", 'answer_with'),
            ('a_run_that_changed_after_the_message_was_still_waiting_when_it_was_sent',
             'if current.stat().st_mtime >= sent:', 'if False:', 'waited'),
            ('a_message_names_its_run_when_another_was_waiting', 'if others and', 'if False and', 'answer_with'),
            ('a_message_names_its_run_when_another_was_waiting', "other['consumed_at'] > created", 'False',
             'answer_with'),
            ('only_the_cards_latest_request_is_open', "other['issued_at'] > entry['issued_at']", 'False',
             'answer_with')):
        check(case, old, new, gate=gate, suite=RelayedMessage)

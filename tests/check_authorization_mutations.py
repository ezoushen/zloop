"""Run with python tests/check_authorization_mutations.py. Mutate only in-memory gate code."""
import inspect
import unittest
from unittest.mock import patch

from test_authorization_gate import AuthorizationGate
import external_authorization


def check(case, old, new, expected='0 != 2'):
    source = inspect.getsource(external_authorization.authorized)
    if source.count(old) != 1:
        raise AssertionError(f'expected one mutation site for {old!r}')
    namespace = {}
    exec(source.replace(old, new), vars(external_authorization), namespace)
    with patch.object(external_authorization, 'authorized', namespace['authorized']):
        result = AuthorizationGate('test_' + case).run()
    if result.errors or len(result.failures) != 1 or expected not in result.failures[0][1]:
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

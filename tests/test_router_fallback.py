#!/usr/bin/env python3
"""Rule-first routing and the configured fallback when the decision model fails."""

import json
import unittest

from router_case import RouterCase, models


class Fallbacks(RouterCase):
    def test_offline_rule_hit_and_miss_never_consult_without_assignment(self):
        self.decision_router()
        self.data['profiles'] = {'balanced': {'builder': {'candidate': 'sol'}}}
        self.data['router'].update(fallback_profile='balanced', consult='after-failure')
        self.save()
        hit = self.resolve()
        self.assertEqual((hit.get('candidate'), hit.get('selection_source')), ('sol', 'rule-profile'))
        miss = self.resolve(excluded_candidates={'sol': 'Unavailable for this review.'})
        self.assertEqual(miss['status'], 'selection_required')
        self.assertEqual(miss['selection_router']['type'], 'decision-model')
        self.assertEqual(self.resolve(candidate='luna')['candidate'], 'luna')
        self.assertEqual(self.resolve(selection=self.choose('opus'))['candidate'], 'opus')
        self.assertEqual(self.requests, [])

    def test_decision_failure_uses_the_configured_fallback_profile(self):
        self.fallback_router()
        result = self.resolve(assignment='Underspecified task.', target_runtime='codex')
        self.assertEqual(len(self.requests), 2)  # one decision, scored in both option orders
        self.assertEqual(result['candidate'], 'sol')
        self.assertEqual(result['settings'], {'model': 'codex/sol', 'effort': 'high'})
        self.assertEqual(result['selection_source'], 'fallback-profile')
        self.assertEqual(result['decision_model']['choice'], 'abstain')
        self.assertIn('selection_error', result)

    def test_rule_first_router_consults_only_after_a_failure_or_without_a_rule(self):
        self.decision_router()
        self.data['profiles'] = {'balanced': {'builder': {'candidate': 'sol', 'thinking': 'high'}}}
        self.data['router'].update(fallback_profile='balanced', consult='after-failure')
        self.save()
        journal = self.root / 'decisions.jsonl'
        routine = self.resolve(assignment='Implement ticket 1.', target_runtime='codex',
                               journal=journal, assignment_id='t1/attempt-1')
        self.assertEqual((routine['candidate'], routine['settings']), ('sol', {'model': 'codex/sol', 'effort': 'high'}))
        self.assertEqual(routine['selection_source'], 'rule-profile')
        self.assertEqual(self.requests, [])
        self.assertFalse(journal.exists())
        retry = self.resolve(assignment='Implement ticket 1.', target_runtime='codex', journal=journal,
                             assignment_id='t1/attempt-2', after_failure='Attempt 1 failed review: F-01 reproduced.')
        self.assertEqual(retry['selection_source'], 'decision-model')
        self.assertIn('Earlier attempt failed: Attempt 1 failed review: F-01 reproduced.', self.requests[0]['state'])
        # Without an eligible rule candidate for the target pool, the router is consulted as before.
        self.requests.clear()
        unruled = self.resolve(assignment='Implement ticket 2.', target_runtime='claude')
        self.assertEqual(unruled['selection_source'], 'decision-model')
        self.assertEqual(len(self.requests), 2)  # one decision, scored in both option orders
        # A rule that cannot apply to this assignment leaves the choice to the router.
        pinned = self.resolve(assignment='Implement ticket 2.', target_runtime='codex', task={'model': 'codex/luna'})
        self.assertEqual((pinned['candidate'], pinned['selection_source']), ('luna', 'decision-model'))
        self.data['router'].pop('fallback_profile')
        self.save()
        with self.assertRaisesRegex(ValueError, 'fallback_profile'):
            self.resolve(assignment='Implement ticket 3.', target_runtime='codex')

    def test_rule_first_router_settles_a_cross_runtime_pool_when_rule_candidate_is_eligible(self):
        self.decision_router()
        self.data['profiles'] = {'balanced': {'builder': {'candidate': 'sol'}}}
        self.data['router'].update(fallback_profile='balanced', consult='after-failure')
        self.save()
        routine = self.resolve(host='claude', assignment='Implement ticket 1.')
        self.assertEqual((routine['candidate'], routine['selection_source']), ('sol', 'rule-profile'))
        self.assertEqual(self.requests, [])
        # With the rule candidate excluded, the decision model is consulted over remaining candidates.
        narrowed = self.resolve(host='claude', assignment='Implement ticket 1.',
                                excluded_candidates={'sol': 'Codex weekly allowance critical.'})
        self.assertEqual(narrowed['selection_source'], 'decision-model')
        self.assertEqual(len(self.requests), 2)

    def test_partial_fallback_profile_still_returns_host_selection(self):
        self.fallback_router()
        self.data['profiles']['balanced']['builder'] = {'thinking': 'high'}
        self.save()
        result = self.resolve(assignment='Underspecified task.', target_runtime='codex')
        self.assertEqual(result['status'], 'selection_required')
        self.assertEqual(result['selection_router'], {'type': 'host'})
        self.assertNotIn('settings', result)

    def test_fallback_profile_is_not_backend_configuration(self):
        self.fallback_router()
        self.resolve(assignment='Underspecified task.', target_runtime='codex')
        self.assertNotIn('fallback_profile', json.dumps(self.requests))
        policy = models.decisions.effective_policy(
            [(None, {'decisions': self.data['decisions'], 'router': self.data['router']})],
            self.data['router'])
        self.assertNotIn('fallback_profile', policy['backend'])

    def test_fallback_profile_warns_and_never_absorbs_journal_integrity_errors(self):
        self.fallback_router()
        result = self.resolve(assignment='Underspecified task.', target_runtime='codex')
        self.assertIn('decision_fallback', [item['code'] for item in result['decision_warnings']])
        journal = self.root / 'decisions.jsonl'
        self.resolve(assignment='First summary.', target_runtime='codex', journal=journal, assignment_id='t/1')
        changed = self.resolve(assignment='Changed summary.', target_runtime='codex',
                               journal=journal, assignment_id='t/1')
        self.assertEqual(changed['status'], 'selection_required')
        self.assertNotIn('settings', changed)

    def test_unknown_fallback_profile_is_a_configuration_error(self):
        self.fallback_router()
        self.data['router']['fallback_profile'] = 'missing'
        self.save()
        with self.assertRaisesRegex(ValueError, 'missing'):
            self.resolve(assignment='Underspecified task.', target_runtime='codex')
        self.assertEqual(self.requests, [])




if __name__ == '__main__':
    unittest.main()

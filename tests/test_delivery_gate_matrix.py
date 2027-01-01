#!/usr/bin/env python3
"""Exhaustive truth-table and loss-monotonicity matrix for the delivery gate (`next_tickets.chain_problems`).

Runs directly against `chain_problems` with an in-memory commit DAG so thousands of permutations of sessions,
full reads, delta passes, settle orientations, kept/dropped commits, collection orders, plans and lost reports execute
in a few seconds.
"""
from contextlib import closing
from itertools import combinations, product
import json
from pathlib import Path
import random
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from support import worker_lifecycle
import finding_record
import next_tickets

BASE_ROW = {
    'axis': 'spec',
    'scope': 'changed here',
    'priority': 'correctness first',
    'trace': 'open() is never closed',
    'class': 'leaked handle',
    'anchor': {'file': 'code.py', 'line': 1, 'text': 'open(path)'},
    'instances': [],
    'search': 'git grep -n "open("',
}

# Every (verdict, disposition) orientation a review row can take, plus None for a clean empty report.
ORIENTATIONS = (
    None,
    ('CONFIRMED', 'comment'),
    ('UNVERIFIED', 'comment'),
    ('UNVERIFIED', 'dismissed'),
    ('CONFIRMED', 'fixed'),
    ('UNVERIFIED', 'fixed'),
    ('CONFIRMED', 'dismissed'),
    ('CONFIRMED', 'follow-up'),
    ('UNVERIFIED', 'follow-up'),
    ('FALSE-POSITIVE', 'dismissed'),
)


def make_row(fid, verdict, disposition):
    return dict(BASE_ROW, id=fid, verdict=verdict, disposition=disposition)


def is_settling(orientation):
    if orientation is None:
        return False
    verdict, disposition = orientation
    return (verdict == 'FALSE-POSITIVE' or disposition in ('fixed', 'follow-up')
            or verdict == 'CONFIRMED' and disposition == 'dismissed')


def confirms_row(orientation):
    if orientation is None:
        return False
    verdict, disposition = orientation
    return verdict == 'CONFIRMED' or disposition == 'fixed'


class MatrixFixture:
    """Fast SQLite + report-file fixture for invoking `next_tickets.chain_problems` against an arbitrary commit DAG."""

    def __init__(self, tmpdir):
        self.root = Path(tmpdir)
        self.issues = self.root / '.scratch'
        self.reports = self.issues / 'fx' / 'reports'
        self.reports.mkdir(parents=True, exist_ok=True)
        self.state = self.reports / 'workers.sqlite'
        self.counter = 0

    def evaluate(self, ancestors, base, head, events, review_by, *, planned_legacy=(), lose=()):
        """Build a fresh workers.sqlite from `events`, optionally corrupt/delete attempts in `lose`, and return
        `chain_problems('fx', fm)`."""
        if self.state.exists():
            self.state.unlink()
        self.counter += 1
        lose_map = dict(lose) if isinstance(lose, (list, tuple)) else dict(lose.items())
        with closing(sqlite3.connect(self.state)) as db, db:
            db.execute('CREATE TABLE attempts (id TEXT PRIMARY KEY, data TEXT NOT NULL)')
            db.execute('CREATE TABLE findings (finding TEXT PRIMARY KEY)')
            db.execute('CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, attempt TEXT NOT NULL, '
                       'kind TEXT NOT NULL, payload TEXT NOT NULL, acknowledged INTEGER NOT NULL)')
            for fid in planned_legacy:
                db.execute('INSERT OR IGNORE INTO findings VALUES (?)', (fid,))
            for index, ev in enumerate(events, 1):
                if ev['kind'] == 'plan':
                    fids = list(ev.get('findings', ()))
                    replace = bool(ev.get('replace', False))
                    if replace:
                        db.execute('DELETE FROM findings')
                    db.executemany('INSERT OR IGNORE INTO findings VALUES (?)', [(f,) for f in fids])
                    if fids or replace:
                        db.execute(
                            "INSERT INTO events (attempt, kind, payload, acknowledged) "
                            "VALUES ('plan', 'plan-findings', ?, 1)",
                            (json.dumps({'job': 'repair', 'findings': fids, 'replace': replace}),))
                    continue
                name = ev['name']
                report_path = self.reports / f'c{self.counter}-{index}.md'
                if ev['kind'] == 'review':
                    rows = [make_row(fid, v, d) for fid, v, d in ev.get('rows', ())]
                    status = ev.get('status')
                    if status is None:
                        status = 'findings' if any(not finding_record.closed(r) for r in rows) else 'clean'
                    doc_status = ev.get('documentation', 'passed')
                    content = (f'---\nreview_status: {status}\ndocumentation_status: {doc_status}\n'
                               f'review_head: {ev["to"]}\nreview_diff_base: {base}\n---\n## Findings\n'
                               + ''.join(json.dumps(r) + '\n' for r in rows))
                    report_path.write_text(content)
                    saved = {
                        'attempt': name,
                        'job': 'diff-review',
                        'native_session': ev.get('session', f'sess-{index}'),
                        'head': ev['to'],
                        'diff_base': ev['since'],
                        'angle': ev.get('angle', 'all'),
                        'declined': bool(ev.get('declined', False)),
                        'result': {
                            'status': 'completed',
                            'head': ev['to'],
                            'resolved_head': ev['to'],
                            'report': str(report_path),
                            'report_copy': str(report_path),
                            'verdict': {'review_status': status, 'documentation_status': doc_status},
                        },
                    }
                    if ev.get('autofix_planned'):
                        saved['result']['planned'] = list(ev['autofix_planned'])
                        db.executemany('INSERT OR IGNORE INTO findings VALUES (?)',
                                       [(f,) for f in ev['autofix_planned']])
                        if not ev.get('legacy_autofix'):
                            db.execute(
                                "INSERT INTO events (attempt, kind, payload, acknowledged) "
                                "VALUES (?, 'plan-findings', ?, 1)",
                                (name, json.dumps({'job': 'repair', 'findings': list(ev['autofix_planned']),
                                                   'replace': False})))
                elif ev['kind'] == 'reproduce':
                    verdicts = ev.get('verdicts', ())
                    assigned = list(ev.get('assigned', [fid for fid, _ in verdicts]))
                    content = 'Ran it.\n\n' + ''.join(f'{fid}: {v}\n' for fid, v in verdicts)
                    report_path.write_text(content)
                    saved = {
                        'attempt': name,
                        'job': 'reproduce',
                        'native_session': ev.get('session', f'repro-{index}'),
                        'head': ev['to'],
                        'reproduces': assigned,
                        'declined': bool(ev.get('declined', False)),
                        'result': {
                            'status': 'completed',
                            'head': ev['to'],
                            'resolved_head': ev['to'],
                            'report': str(report_path),
                            'report_copy': str(report_path),
                        },
                    }
                else:
                    raise ValueError(ev['kind'])

                how = lose_map.get(name)
                if how == 'key':
                    saved['result'].pop('report_copy', None)
                elif how == 'null':
                    saved['result']['report_copy'] = None
                elif how == 'deleted':
                    report_path.unlink()
                elif how == 'emptied':
                    report_path.write_text('')
                elif how == 'corrupt':
                    report_path.write_text('## Findings\n{}\n')

                db.execute('INSERT INTO attempts VALUES (?, ?)', (name, json.dumps(saved)))
                db.execute("INSERT INTO events (attempt, kind, payload, acknowledged) VALUES (?, 'register', '{}', 1)",
                           (name,))
                db.execute("INSERT INTO events (attempt, kind, payload, acknowledged) VALUES (?, 'result', '{}', 1)",
                           (name,))

        fm = {'review_diff_base': base, 'review_head': head, 'review_by': list(review_by)}

        def fake_is_ancestor(_root, older, newer):
            return older == newer or older in ancestors.get(newer, ())

        def fake_resolve(_root, ref, *_args):
            return ref

        with patch.object(next_tickets, 'ISSUES', self.issues), \
                patch.object(next_tickets, 'ROOT', self.root), \
                patch.object(worker_lifecycle, 'is_ancestor', side_effect=fake_is_ancestor), \
                patch.object(worker_lifecycle, 'resolve_commit', side_effect=fake_resolve):
            problems = next_tickets.chain_problems('fx', fm)
        for path in self.reports.glob(f'c{self.counter}-*.md'):
            path.unlink(missing_ok=True)
        return problems


class DeliveryGateMatrix(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fixture = MatrixFixture(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_kept_two_round_truth_table(self):
        """Exhaustive kept-commit truth table: Round 1 orientation x mid event x Round 2 session/range/orientation."""
        ancestors = {'c1': {'c0'}, 'c2': {'c0', 'c1'}}
        checked = 0
        mid_events = (
            'none',
            'repro_c1_conf',
            'repro_c1_fp',
            'repro_c1_unv',
            'repro_c2_conf',
            'repro_c2_fp',
            'plan',
        )
        r2_modes = (
            ('full', 'S2', 'all'),
            ('full', 'S1', 'all'),
            ('delta', 'S2', 'all'),
            ('delta', 'S1', 'all'),
            ('angle_plus_delta', 'S2', 'Security'),
        )
        r2_orientations = (
            None,
            ('CONFIRMED', 'fixed'),
            ('UNVERIFIED', 'fixed'),
            ('CONFIRMED', 'dismissed'),
            ('CONFIRMED', 'follow-up'),
            ('FALSE-POSITIVE', 'dismissed'),
            ('UNVERIFIED', 'follow-up'),
            ('UNVERIFIED', 'dismissed'),
            ('UNVERIFIED', 'comment'),
            ('CONFIRMED', 'comment'),
        )

        mismatches = []
        for r1_ori, mid, (r2_kind, r2_sess, r2_angle), r2_ori in product(
                ORIENTATIONS, mid_events, r2_modes, r2_orientations):
            events = []
            r1_rows = [('F-1', *r1_ori)] if r1_ori else []
            events.append({'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1',
                           'rows': r1_rows})
            if mid == 'repro_c1_conf':
                events.append({'kind': 'reproduce', 'name': 'p/m', 'to': 'c1', 'verdicts': [('F-1', 'CONFIRMED')]})
            elif mid == 'repro_c1_fp':
                events.append({'kind': 'reproduce', 'name': 'p/m', 'to': 'c1', 'verdicts': [('F-1', 'FALSE-POSITIVE')]})
            elif mid == 'repro_c1_unv':
                events.append({'kind': 'reproduce', 'name': 'p/m', 'to': 'c1', 'verdicts': [('F-1', 'UNVERIFIED')]})
            elif mid == 'repro_c2_conf':
                events.append({'kind': 'reproduce', 'name': 'p/m', 'to': 'c2', 'verdicts': [('F-1', 'CONFIRMED')]})
            elif mid == 'repro_c2_fp':
                events.append({'kind': 'reproduce', 'name': 'p/m', 'to': 'c2', 'verdicts': [('F-1', 'FALSE-POSITIVE')]})
            elif mid == 'plan':
                events.append({'kind': 'plan', 'findings': ['F-1']})

            r2_rows = [('F-1', *r2_ori)] if r2_ori else []
            if r2_kind == 'full':
                events.append({'kind': 'review', 'name': 'p/2', 'session': r2_sess, 'since': 'c0', 'to': 'c2',
                               'rows': r2_rows})
                review_by = ['p/2']
            elif r2_kind == 'delta':
                events.append({'kind': 'review', 'name': 'p/2', 'session': r2_sess, 'since': 'c1', 'to': 'c2',
                               'rows': r2_rows})
                review_by = ['p/2']
            else:
                events.append({'kind': 'review', 'name': 'p/2a', 'session': r2_sess, 'since': 'c0', 'to': 'c2',
                               'angle': r2_angle, 'rows': r2_rows})
                events.append({'kind': 'review', 'name': 'p/2b', 'session': r2_sess, 'since': 'c1', 'to': 'c2',
                               'angle': 'all', 'rows': r2_rows})
                review_by = ['p/2b']

            # Independent specification oracle for this kept 2-round case:
            confirmed = (confirms_row(r1_ori) or confirms_row(r2_ori)
                         or mid in ('repro_c1_conf', 'repro_c2_conf', 'plan'))

            # `with_dispositions` preserves `follow-up` (any verdict) and `(CONFIRMED, dismissed)` across reproduce.
            kept_decision = r1_ori is not None and (
                r1_ori[1] == 'follow-up' or r1_ori == ('CONFIRMED', 'dismissed'))
            c1_settled = (r1_ori is not None and is_settling(r1_ori) and mid != 'repro_c1_conf') or (
                mid == 'repro_c1_fp') or (mid == 'repro_c1_conf' and kept_decision)
            if not confirmed:
                still_open = False
            elif r2_ori is not None:
                still_open = not is_settling(r2_ori)
            elif mid == 'repro_c2_fp':
                still_open = False
            elif mid == 'repro_c2_conf':
                still_open = not kept_decision
            else:
                listed_anywhere = r1_ori is not None or mid.startswith('repro_')
                still_open = (not c1_settled) or (not listed_anywhere)

            if not confirmed:
                c1_needs_second = False
            elif r1_ori is not None:
                c1_needs_second = not c1_settled
            else:
                c2_review_open = (r2_ori is not None and not is_settling(r2_ori)
                                  and r2_kind in ('full', 'angle_plus_delta'))
                c1_needs_second = (mid == 'repro_c1_conf') and not c2_review_open

            c2_needs_second = (confirmed and r2_ori is not None and not is_settling(r2_ori)
                               and r2_kind in ('full', 'angle_plus_delta') and not c1_needs_second)

            has_second_for_c1 = (r2_kind == 'full' and r2_sess != 'S1')
            expected_accept = (not still_open) and (not c1_needs_second or has_second_for_c1) and (not c2_needs_second)

            problems = self.fixture.evaluate(ancestors, 'c0', 'c2', events, review_by)
            if (not problems) != expected_accept:
                mismatches.append((r1_ori, mid, r2_kind, r2_sess, r2_ori, expected_accept, problems))
            checked += 1
        self.assertEqual(mismatches[:5], [], f'{len(mismatches)} mismatches out of {checked}: {mismatches[:5]}')
        self.assertEqual(checked, 3500)

    def test_dropped_commit_truth_table(self):
        """Exhaustive dropped-commit truth table across both branch-from-base and branch-from-intermediate topologies."""
        topologies = (
            ('from_base', {'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'cd': {'c0'}}),
            ('from_c1', {'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'cd': {'c0', 'c1'}}),
        )
        dropped_settles = (
            'none',
            'repro_fp',
            'repro_conf',
            'repro_unv',
            'rev_fp',
            'rev_fixed',
            'rev_unv_followup',
        )
        branch_endings = (
            'delta_s1_fixed',      # (cd..c2, S1, fixed) -> no 2nd full read
            'full_s1_fixed',       # (c0..c2, S1, fixed) -> same session
            'full_s2_fixed',       # (c0..c2, S2, fixed) -> valid 2nd full read of head
            'full_s2_below_head',  # (c0..c1, S2, fixed) + (c1..c2, S2, clean) -> below head!
            'angle_s2_plus_delta', # (c0..c2, S2, Security, fixed) + (cd..c2, S1, fixed) -> angle only
            's2_confirms_then_s2', # (c0..c1, S2, CONFIRMED) + (c0..c2, S2, fixed) -> tests stealing `first`!
        )
        checked = 0
        mismatches = []
        for topo_name, ancestors in topologies:
            for d_ori, d_mid, ending in product(ORIENTATIONS, dropped_settles, branch_endings):
                events = [{'kind': 'review', 'name': 'p/d1', 'session': 'S1', 'since': 'c0', 'to': 'cd',
                           'rows': [('F-1', *d_ori)] if d_ori else []}]
                if d_mid == 'repro_fp':
                    events.append({'kind': 'reproduce', 'name': 'p/dm', 'to': 'cd', 'verdicts': [('F-1', 'FALSE-POSITIVE')]})
                elif d_mid == 'repro_conf':
                    events.append({'kind': 'reproduce', 'name': 'p/dm', 'to': 'cd', 'verdicts': [('F-1', 'CONFIRMED')]})
                elif d_mid == 'repro_unv':
                    events.append({'kind': 'reproduce', 'name': 'p/dm', 'to': 'cd', 'verdicts': [('F-1', 'UNVERIFIED')]})
                elif d_mid == 'rev_fp':
                    events.append({'kind': 'review', 'name': 'p/dm', 'session': 'S1', 'since': 'c0', 'to': 'cd',
                                   'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]})
                elif d_mid == 'rev_fixed':
                    events.append({'kind': 'review', 'name': 'p/dm', 'session': 'S1', 'since': 'c0', 'to': 'cd',
                                   'rows': [('F-1', 'CONFIRMED', 'fixed')]})
                elif d_mid == 'rev_unv_followup':
                    events.append({'kind': 'review', 'name': 'p/dm', 'session': 'S1', 'since': 'c0', 'to': 'cd',
                                   'rows': [('F-1', 'UNVERIFIED', 'follow-up')]})

                if ending == 'delta_s1_fixed':
                    events.append({'kind': 'review', 'name': 'p/end', 'session': 'S1', 'since': 'cd', 'to': 'c2',
                                   'rows': [('F-1', 'CONFIRMED', 'fixed')]})
                    review_by = ['p/end']
                elif ending == 'full_s1_fixed':
                    events.append({'kind': 'review', 'name': 'p/end', 'session': 'S1', 'since': 'c0', 'to': 'c2',
                                   'rows': [('F-1', 'CONFIRMED', 'fixed')]})
                    review_by = ['p/end']
                elif ending == 'full_s2_fixed':
                    events.append({'kind': 'review', 'name': 'p/end', 'session': 'S2', 'since': 'c0', 'to': 'c2',
                                   'rows': [('F-1', 'CONFIRMED', 'fixed')]})
                    review_by = ['p/end']
                elif ending == 'full_s2_below_head':
                    events.append({'kind': 'review', 'name': 'p/b1', 'session': 'S2', 'since': 'c0', 'to': 'c1',
                                   'rows': [('F-1', 'CONFIRMED', 'fixed')]})
                    events.append({'kind': 'review', 'name': 'p/end', 'session': 'S2', 'since': 'c1', 'to': 'c2',
                                   'rows': []})
                    review_by = ['p/end']
                elif ending == 'angle_s2_plus_delta':
                    events.append({'kind': 'review', 'name': 'p/ang', 'session': 'S2', 'since': 'c0', 'to': 'c2',
                                   'angle': 'Security', 'rows': [('F-1', 'CONFIRMED', 'fixed')]})
                    events.append({'kind': 'review', 'name': 'p/end', 'session': 'S1', 'since': 'cd', 'to': 'c2',
                                   'rows': [('F-1', 'CONFIRMED', 'fixed')]})
                    review_by = ['p/end']
                else:  # s2_confirms_then_s2
                    events.append({'kind': 'review', 'name': 'p/c1', 'session': 'S2', 'since': 'c0', 'to': 'c1',
                                   'rows': [('F-1', 'CONFIRMED', 'comment')]})
                    events.append({'kind': 'review', 'name': 'p/end', 'session': 'S2', 'since': 'c0', 'to': 'c2',
                                   'rows': [('F-1', 'CONFIRMED', 'fixed')]})
                    review_by = ['p/end']

                d_review_raised = (
                    (d_ori is not None and (not is_settling(d_ori) or confirms_row(d_ori)))
                    or d_mid == 'rev_fixed'
                )
                d_repro_only = (not d_review_raised) and (d_mid == 'repro_conf') and (ending != 's2_confirms_then_s2')
                cd_confirmed = d_review_raised or d_repro_only

                if ending == 's2_confirms_then_s2':
                    # In `from_c1`, c1 is an ancestor of cd, so c1 precedes cd in `started` and S2 is always `first`.
                    # In `from_base`, cd precedes c1 by collection order: if cd genuinely raised/confirmed F-1, S1 was
                    # reader 1 and S2 at c2 is reader 2; otherwise c1 (S2) is `first` and S2 cannot be its own reader.
                    expected_accept = (topo_name == 'from_base') and d_review_raised
                elif not cd_confirmed:
                    expected_accept = True
                else:
                    expected_accept = (ending == 'full_s2_fixed')

                problems = self.fixture.evaluate(ancestors, 'c0', 'c2', events, review_by)
                if (not problems) != expected_accept:
                    mismatches.append((topo_name, d_ori, d_mid, ending, expected_accept, problems))
                checked += 1
        self.assertEqual(mismatches[:5], [], f'{len(mismatches)} mismatches out of {checked}: {mismatches[:5]}')
        self.assertEqual(checked, 840)

    def test_confirmation_timing_and_trailing_events_matrix(self):
        """Collection-order permutations: candidate S2 full read before vs after confirmation, plus trailing noise."""
        kept_anc = {'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'c3': {'c0', 'c1', 'c2'}}
        drop_anc = {'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'cd': {'c0'}}
        confirm_kinds = ('repro_c1', 'repro_c2', 'review_c1_sec', 'plan', 'autofix_declined', 'legacy_plan')
        trailing_kinds = ('none', 'late_repro_fp', 'late_dup_confirm', 'late_clean_angle', 'late_delta_fp')
        checked = 0
        mismatches = []

        for dropped, confirm_kind, before_confirm, trailing in product(
                (False, True), confirm_kinds, (True, False), trailing_kinds):
            ancestors = drop_anc if dropped else kept_anc
            first = 'cd' if dropped else 'c1'
            head = 'c2' if dropped else 'c3'
            s2_head = 'c2'

            events = [{'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': first,
                       'rows': [('F-1', 'UNVERIFIED', 'comment')]}]
            planned_legacy = ()

            def add_confirm():
                nonlocal planned_legacy
                if confirm_kind == 'repro_c1':
                    events.append({'kind': 'reproduce', 'name': 'p/cf', 'to': first, 'verdicts': [('F-1', 'CONFIRMED')]})
                elif confirm_kind == 'repro_c2':
                    events.append({'kind': 'reproduce', 'name': 'p/cf', 'to': 'c2', 'verdicts': [('F-1', 'CONFIRMED')]})
                elif confirm_kind == 'review_c1_sec':
                    events.append({'kind': 'review', 'name': 'p/cf', 'session': 'S3', 'since': 'c0', 'to': 'c1',
                                   'angle': 'Security', 'rows': [('F-1', 'CONFIRMED', 'comment')]})
                elif confirm_kind == 'plan':
                    events.append({'kind': 'plan', 'findings': ['F-1']})
                elif confirm_kind == 'autofix_declined':
                    events.append({'kind': 'review', 'name': 'p/cf', 'session': 'S3', 'since': 'c0', 'to': 'c1',
                                   'rows': [('F-1', 'CONFIRMED', 'comment')], 'declined': True,
                                   'autofix_planned': ['F-1']})
                elif confirm_kind == 'legacy_plan':
                    planned_legacy = ('F-1',)

            if before_confirm:
                events.append({'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': s2_head,
                               'rows': []})
                add_confirm()
                delta_since = first if dropped else 'c2'
                events.append({'kind': 'review', 'name': 'p/3', 'session': 'S1', 'since': delta_since, 'to': head,
                               'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]})
                review_by = ['p/3']
            else:
                add_confirm()
                events.append({'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': head,
                               'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]})
                review_by = ['p/2']

            if trailing == 'late_repro_fp':
                events.append({'kind': 'reproduce', 'name': 'p/t', 'to': first, 'verdicts': [('F-1', 'FALSE-POSITIVE')]})
            elif trailing == 'late_dup_confirm':
                events.append({'kind': 'review', 'name': 'p/t', 'session': 'S4', 'since': 'c0', 'to': first,
                               'rows': [('F-1', 'CONFIRMED', 'comment')]})
            elif trailing == 'late_clean_angle':
                events.append({'kind': 'review', 'name': 'p/t', 'session': 'S4', 'since': 'c0', 'to': first,
                               'angle': 'Standards', 'rows': []})
            elif trailing == 'late_delta_fp':
                events.append({'kind': 'review', 'name': 'p/t', 'session': 'S4', 'since': head, 'to': head,
                               'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]})

            problems = self.fixture.evaluate(ancestors, 'c0', head, events, review_by, planned_legacy=planned_legacy)
            if before_confirm:
                # A late FALSE-POSITIVE reproduce at kept c1 settles c1, except when `repro_c2` confirmed F-1 at c2
                # itself (so c2 becomes the confirming full read with no second full read after it).
                expected_accept = (not dropped) and (trailing == 'late_repro_fp') and (confirm_kind != 'repro_c2')
            elif trailing == 'late_dup_confirm' and dropped:
                # Dropped commit is incomparable with c2, so a late CONFIRMED collected after p/2 reopens F-1.
                expected_accept = False
            else:
                expected_accept = True

            if (not problems) != expected_accept:
                mismatches.append((dropped, confirm_kind, before_confirm, trailing, expected_accept, problems))
            checked += 1
        self.assertEqual(mismatches[:5], [], f'{len(mismatches)} mismatches out of {checked}: {mismatches[:5]}')
        self.assertEqual(checked, 120)

    def test_exhaustive_loss_monotonicity(self):
        """Losing or corrupting any single report (or pair of reports) can NEVER turn a refusal into acceptance,
        unless a lost review was the sole witness of a finding and a later independent full read covered it."""
        kept2 = {'c1': {'c0'}, 'c2': {'c0', 'c1'}}
        kept3 = {'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'c3': {'c0', 'c1', 'c2'}}
        kept4 = {'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'c3': {'c0', 'c1', 'c2'}, 'c4': {'c0', 'c1', 'c2', 'c3'}}
        drop0 = {'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'cd': {'c0'}}
        drop1 = {'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'cd': {'c0', 'c1'}}

        refused_cases = [
            ('clean_then_confirm_delta_kept', kept3, 'c3', ['p/3'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': []},
                {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S2', 'since': 'c2', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('clean_then_confirm_same_sess_dropped', drop0, 'c2', ['p/3'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'cd', 'rows': []},
                {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('dropped_fp_then_s2_kept', drop0, 'c2', ['p/3'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'cd', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
                {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('pre_confirm_repro_kept', kept3, 'c3', ['p/4'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'UNVERIFIED', 'comment')]},
                {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/3', 'to': 'c1', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/4', 'session': 'S1', 'since': 'c2', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('pre_confirm_with_earlier_unv_repro', kept3, 'c3', ['p/5'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'UNVERIFIED', 'comment')]},
                {'kind': 'reproduce', 'name': 'p/2', 'to': 'c1', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/4', 'to': 'c2', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/5', 'session': 'S1', 'since': 'c2', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('pre_confirm_with_earlier_clean_angle', kept3, 'c3', ['p/5'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'UNVERIFIED', 'comment')]},
                {'kind': 'review', 'name': 'p/2', 'session': 'S3', 'since': 'c0', 'to': 'c1', 'angle': 'Standards', 'rows': []},
                {'kind': 'review', 'name': 'p/3', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/4', 'to': 'c2', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/5', 'session': 'S1', 'since': 'c2', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('double_loss_same_session_fp', kept3, 'c3', ['p/4'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': []},
                {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'UNVERIFIED', 'comment')]},
                {'kind': 'reproduce', 'name': 'p/3', 'to': 'c2', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/4', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
            ]),
            ('dropped_unv_settled_on_dropped', drop1, 'c2', ['p/3'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'cd', 'rows': [('F-1', 'UNVERIFIED', 'comment')]},
                {'kind': 'reproduce', 'name': 'p/2', 'to': 'cd', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S1', 'since': 'cd', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('repro_on_clean_kept_then_s2', kept3, 'c3', ['p/4'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': []},
                {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                {'kind': 'reproduce', 'name': 'p/3', 'to': 'c1', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/4', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('repro_on_clean_dropped_then_s2', drop0, 'c2', ['p/4'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'cd', 'rows': []},
                {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                {'kind': 'reproduce', 'name': 'p/3', 'to': 'cd', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'review', 'name': 'p/4', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('repro_only_same_sess_kept', kept2, 'c2', ['p/3'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/2', 'to': 'c1', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S1', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('repro_only_angle_dropped', drop0, 'c2', ['p/4'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'cd', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/2', 'to': 'cd', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'angle': 'Security', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
                {'kind': 'review', 'name': 'p/4', 'session': 'S1', 'since': 'cd', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('multi_finding_repro_f1_s2_f2', kept3, 'c3', ['p/4'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/2', 'to': 'c1', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S2', 'since': 'c0', 'to': 'c2',
                 'rows': [('F-1', 'CONFIRMED', 'fixed'), ('F-2', 'CONFIRMED', 'comment')]},
                {'kind': 'review', 'name': 'p/4', 'session': 'S2', 'since': 'c2', 'to': 'c3',
                 'rows': [('F-2', 'CONFIRMED', 'fixed')]},
            ]),
            ('downgraded_to_unverified_dismissed', kept2, 'c2', ['p/2'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'UNVERIFIED', 'dismissed')]},
            ]),
            ('clean_incomplete_confirm_delta', kept4, 'c4', ['p/4'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': []},
                {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'status': 'incomplete', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S3', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed'), ('F-2', 'CONFIRMED', 'comment')]},
                {'kind': 'review', 'name': 'p/4', 'session': 'S3', 'since': 'c3', 'to': 'c4', 'rows': [('F-2', 'CONFIRMED', 'fixed')]},
            ]),
            ('replan_after_clear', drop0, 'c2', ['p/3'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'cd', 'rows': [('F-1', 'UNVERIFIED', 'comment')]},
                {'kind': 'plan', 'findings': ['F-1']},
                {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': []},
                {'kind': 'plan', 'findings': [], 'replace': True},
                {'kind': 'plan', 'findings': ['F-1']},
                {'kind': 'review', 'name': 'p/3', 'session': 'S1', 'since': 'cd', 'to': 'c2', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
            ]),
            ('reopened_at_c1', kept3, 'c3', ['p/5'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                {'kind': 'reproduce', 'name': 'p/2', 'to': 'c1', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': []},
                {'kind': 'review', 'name': 'p/4', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                {'kind': 'review', 'name': 'p/5', 'session': 'S1', 'since': 'c2', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('paired_loss_clean_and_assigned_repro_issue_112', kept3, 'c3', ['p/4'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': []},
                {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/3', 'to': 'c2', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/4', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('two_lost_reproduces_earlier_unverified', kept3, 'c3', ['p/5'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/2', 'to': 'c1', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/4', 'to': 'c2', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/5', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('lost_repro_at_c1_and_later_angle_at_c2', kept3, 'c3', ['p/4'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/2', 'to': 'c1', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'angle': 'Security', 'rows': []},
                {'kind': 'review', 'name': 'p/4', 'session': 'S1', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('lost_repro_pollutes_confirmed_for_earlier_unverified_finding', kept3, 'c3', ['p/4'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': [('F-2', 'UNVERIFIED', 'comment')]},
                {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                {'kind': 'reproduce', 'name': 'p/3', 'to': 'c1', 'verdicts': [('F-2', 'FALSE-POSITIVE')]},
                {'kind': 'review', 'name': 'p/4', 'session': 'S2', 'since': 'c0', 'to': 'c3',
                 'rows': [('F-1', 'CONFIRMED', 'fixed'), ('F-2', 'FALSE-POSITIVE', 'dismissed')]},
            ]),
            ('lost_repro_settled_earlier_commit_c1', kept3, 'c3', ['p/4'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                {'kind': 'reproduce', 'name': 'p/2', 'to': 'c1', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-2', 'CONFIRMED', 'comment')]},
                {'kind': 'review', 'name': 'p/4', 'session': 'S2', 'since': 'c0', 'to': 'c3',
                 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed'), ('F-2', 'CONFIRMED', 'fixed')]},
            ]),
            ('cross_commit_followup_inheritance_lost_review', kept4, 'c4', ['p/5'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'UNVERIFIED', 'follow-up')]},
                {'kind': 'review', 'name': 'p/2', 'session': 'S1', 'since': 'c0', 'to': 'c2', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/3', 'to': 'c2', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/4', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-2', 'CONFIRMED', 'comment')]},
                {'kind': 'review', 'name': 'p/5', 'session': 'S2', 'since': 'c0', 'to': 'c4',
                 'rows': [('F-1', 'CONFIRMED', 'fixed'), ('F-2', 'CONFIRMED', 'fixed')]},
            ]),
            ('early_lost_confirm_for_late_unverified_target', kept4, 'c4', ['p/4'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S3', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
                {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': []},
                {'kind': 'review', 'name': 'p/3', 'session': 'S1', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'UNVERIFIED', 'comment')]},
                {'kind': 'review', 'name': 'p/4', 'session': 'S1', 'since': 'c0', 'to': 'c4', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
            ]),
            ('non_blocker_lost_repro_after_settled_review', kept4, 'c4', ['p/5'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S3', 'since': 'c0', 'to': 'c1', 'rows': []},
                {'kind': 'review', 'name': 'p/2', 'session': 'S1', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'UNVERIFIED', 'comment')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
                {'kind': 'reproduce', 'name': 'p/4', 'to': 'c3', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/5', 'session': 'S1', 'since': 'c0', 'to': 'c4', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
            ]),
            ('two_lost_reproduces_reopening_held_commit', kept3, 'c3', ['p/5'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                {'kind': 'reproduce', 'name': 'p/2', 'to': 'c1', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/4', 'to': 'c1', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/5', 'session': 'S1', 'since': 'c2', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('lost_repro_after_settled_blocker_review', kept3, 'c3', ['p/4'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
                {'kind': 'reproduce', 'name': 'p/2', 'to': 'c1', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                {'kind': 'review', 'name': 'p/4', 'session': 'S2', 'since': 'c2', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('lost_repro_after_settled_angle_review', kept3, 'c3', ['p/5'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'angle': 'Security', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
                {'kind': 'reproduce', 'name': 'p/2', 'to': 'c1', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/4', 'to': 'c2', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/5', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('paired_loss_review_and_repro_at_blocker', kept3, 'c3', ['p/4'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/2', 'to': 'c1', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                {'kind': 'review', 'name': 'p/4', 'session': 'S2', 'since': 'c2', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('lost_clean_angle_before_confirmed_repro_at_same_commit', kept3, 'c3', ['p/5'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'angle': 'Security', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/2', 'to': 'c1', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/4', 'to': 'c2', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/5', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('lost_angle_before_settled_blocker_repro_must_not_leak_followup', kept4, 'c4', ['p/5'], [
                {'kind': 'review', 'name': 'p/0', 'session': 'S0', 'since': 'c0', 'to': 'c1', 'angle': 'Security', 'rows': []},
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c2', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/2', 'to': 'c2', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'reproduce', 'name': 'p/2b', 'to': 'c2', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/4', 'to': 'c3', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/5', 'session': 'S2', 'since': 'c0', 'to': 'c4', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('cross_commit_overwrite_of_protected_before_lost_blocker_repro', drop0, 'c2', ['p/4'], [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'angle': 'Security',
                 'rows': [('F-1', 'CONFIRMED', 'dismissed')]},
                {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': 'cd', 'angle': 'Security',
                 'rows': [('F-1', 'UNVERIFIED', 'comment')]},
                {'kind': 'reproduce', 'name': 'p/3', 'to': 'c1', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                {'kind': 'review', 'name': 'p/4', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('diamond_dag_lost_review_must_not_leak_fixed_into_unverified_repro',
             {'c1': {'c0'}, 'c2': {'c0'}, 'c3': {'c0', 'c1', 'c2'}}, 'c3', ['p/4'], [
                 {'kind': 'review', 'name': 'p/0', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': []},
                 {'kind': 'review', 'name': 'p/1', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                 {'kind': 'review', 'name': 'p/2', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': []},
                 {'kind': 'reproduce', 'name': 'p/3', 'to': 'c2', 'verdicts': [('F-1', 'UNVERIFIED')]},
                 {'kind': 'review', 'name': 'p/4', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
             ]),
            ('diamond_dag_lost_repro_must_not_leak_fp_into_unverified_repro',
             {'c1': {'c0'}, 'c2': {'c0'}, 'c3': {'c0', 'c1', 'c2'}}, 'c3', ['p/4'], [
                 {'kind': 'review', 'name': 'p/0', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': []},
                 {'kind': 'review', 'name': 'p/1', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                 {'kind': 'reproduce', 'name': 'p/2', 'to': 'c1', 'verdicts': [('F-1', 'UNVERIFIED')]},
                 {'kind': 'reproduce', 'name': 'p/3', 'to': 'c2', 'verdicts': [('F-1', 'UNVERIFIED')]},
                 {'kind': 'review', 'name': 'p/4', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
             ]),
            *((label, ancestors, head, review_by, events)
              for label, ancestors, head, review_by, _, events in self.settlement_gap_scenarios()),
            ('diamond4_non_target_lost_repro_feeds_target_unverified_repro',
             {'c1': {'c0'}, 'c2': {'c0'}, 'c3': {'c0', 'c1'}, 'c4': {'c0', 'c1', 'c2', 'c3'}}, 'c4', ['p/8'], [
                 {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'angle': 'Security',
                  'rows': [('F-1', 'UNVERIFIED', 'fixed'), ('F-2', 'CONFIRMED', 'follow-up')]},
                 {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'angle': 'Security',
                  'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed'), ('F-2', 'CONFIRMED', 'fixed')]},
                 {'kind': 'reproduce', 'name': 'p/3', 'to': 'c3', 'verdicts': [('F-2', 'UNVERIFIED')]},
                 {'kind': 'review', 'name': 'p/4', 'session': 'S1', 'since': 'c0', 'to': 'c4', 'angle': 'all',
                  'rows': [('F-1', 'CONFIRMED', 'dismissed'), ('F-2', 'CONFIRMED', 'comment')]},
                 {'kind': 'reproduce', 'name': 'p/5', 'to': 'c3', 'verdicts': [('F-1', 'CONFIRMED'), ('F-2', 'UNVERIFIED')]},
                 {'kind': 'review', 'name': 'p/6', 'session': 'S1', 'since': 'c1', 'to': 'c2', 'angle': 'all',
                  'rows': [('F-2', 'CONFIRMED', 'follow-up')]},
                 {'kind': 'reproduce', 'name': 'p/7', 'to': 'c2', 'verdicts': [('F-1', 'UNVERIFIED'), ('F-2', 'UNVERIFIED')]},
                 {'kind': 'review', 'name': 'p/8', 'session': 'S2', 'since': 'c0', 'to': 'c4', 'angle': 'all',
                  'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed'), ('F-2', 'CONFIRMED', 'fixed')]},
             ]),
            ('dropped_target_early_lost_review_defers_to_late_lost_repro',
             drop1, 'c2', ['p/8'], [
                 {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'cd', 'angle': 'Security',
                  'rows': [('F-1', 'UNVERIFIED', 'follow-up')]},
                 {'kind': 'reproduce', 'name': 'p/2', 'to': 'c1', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                 {'kind': 'review', 'name': 'p/3', 'session': 'S2', 'since': 'cd', 'to': 'c1', 'angle': 'Security',
                  'rows': [('F-1', 'UNVERIFIED', 'fixed')]},
                 {'kind': 'review', 'name': 'p/4', 'session': 'S3', 'since': 'c0', 'to': 'c2', 'angle': 'all', 'rows': []},
                 {'kind': 'reproduce', 'name': 'p/5', 'to': 'cd', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                 {'kind': 'reproduce', 'name': 'p/6', 'to': 'c2', 'verdicts': [('F-1', 'CONFIRMED')]},
                 {'kind': 'reproduce', 'name': 'p/7', 'to': 'cd', 'verdicts': [('F-1', 'CONFIRMED')]},
                 {'kind': 'review', 'name': 'p/8', 'session': 'S1', 'since': 'c0', 'to': 'c2', 'angle': 'all',
                  'rows': [('F-1', 'CONFIRMED', 'fixed')]},
             ]),
        ]

        checked = 0
        violations = []
        for label, ancestors, head, review_by, events in refused_cases:
            intact = self.fixture.evaluate(ancestors, 'c0', head, events, review_by)
            self.assertTrue(intact, f'Control case {label} was unexpectedly accepted intact')
            report_events = [ev for ev in events if ev['kind'] in ('review', 'reproduce')]
            names = [ev['name'] for ev in report_events]
            subsets = [(n,) for n in names] + list(combinations(names, 2))
            for lost_names in subsets:
                surviving_fids = set()
                for ev in report_events:
                    if ev['name'] in lost_names:
                        continue
                    if ev['kind'] == 'review':
                        surviving_fids.update(r[0] for r in ev.get('rows', ()))
                    else:
                        surviving_fids.update(ev.get('assigned', [f for f, _ in ev.get('verdicts', ())]))
                all_fids = set()
                for ev in report_events:
                    if ev['kind'] == 'review':
                        all_fids.update(r[0] for r in ev.get('rows', ()))
                    else:
                        all_fids.update(ev.get('assigned', [f for f, _ in ev.get('verdicts', ())]))
                only_lost_review_knew = (
                    any(ev['kind'] == 'review' and ev['name'] in lost_names for ev in report_events)
                    and not (all_fids <= surviving_fids)
                )
                modes = ('deleted', 'emptied', 'corrupt', 'null') if len(lost_names) == 1 else ('deleted',)
                for how in modes:
                    after = self.fixture.evaluate(ancestors, 'c0', head, events, review_by,
                                                  lose=[(n, how) for n in lost_names])
                    if not after and not only_lost_review_knew:
                        violations.append((label, lost_names, how, intact))
                    checked += 1
        # Fresh-session control for issue #112 must stay permitted under paired loss.
        fresh_control = [
            {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': []},
            {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': []},
            {'kind': 'reproduce', 'name': 'p/3', 'to': 'c2', 'verdicts': [('F-1', 'CONFIRMED')]},
            {'kind': 'review', 'name': 'p/4', 'session': 'S3', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
        ]
        self.assertEqual(self.fixture.evaluate(kept3, 'c0', 'c3', fresh_control, ['p/4'],
                                               lose=[('p/1', 'deleted'), ('p/3', 'deleted')]), [])
        # Legacy planned finding: a lost review at a held commit must not leak settlement into a readable UNVERIFIED reproduce.
        legacy_anc = {'c05': {'c0'}, 'c1': {'c0', 'c05'}, 'c2': {'c0', 'c05', 'c1'}, 'c3': {'c0', 'c05', 'c1', 'c2'}}
        legacy_events = [
            {'kind': 'review', 'name': 'p/0', 'session': 'S4', 'since': 'c0', 'to': 'c05', 'rows': []},
            {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'UNVERIFIED', 'comment')]},
            {'kind': 'review', 'name': 'p/2', 'session': 'S3', 'since': 'c0', 'to': 'c2', 'angle': 'Security', 'rows': []},
            {'kind': 'reproduce', 'name': 'p/3', 'to': 'c2', 'verdicts': [('F-1', 'UNVERIFIED')]},
            {'kind': 'review', 'name': 'p/4', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': []},
            {'kind': 'review', 'name': 'p/5', 'session': 'S1', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
        ]
        self.assertTrue(self.fixture.evaluate(legacy_anc, 'c0', 'c3', legacy_events, ['p/5'], planned_legacy=('F-1',)))
        self.assertTrue(self.fixture.evaluate(legacy_anc, 'c0', 'c3', legacy_events, ['p/5'], planned_legacy=('F-1',),
                                              lose=[('p/0', 'deleted'), ('p/2', 'deleted')]))
        self.assertEqual(violations, [], f'Monotonicity violations: {violations}')
        self.assertGreaterEqual(checked, 550)

    def test_adversarial_dag_fuzz_monotonicity_and_crash_freedom(self):
        """Deterministic sweep over 300 diverse kept/dropped/diamond multi-finding histories + single/pair losses:
        asserts zero uncaught exceptions and zero loss-monotonicity violations."""
        rng = random.Random(20270101)
        dags = (
            ({'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'c3': {'c0', 'c1', 'c2'}}, 'c3', ('c1', 'c2', 'c3')),
            ({'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'cd': {'c0'}}, 'c2', ('cd', 'c1', 'c2')),
            ({'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'cd': {'c0', 'c1'}}, 'c2', ('cd', 'c1', 'c2')),
            ({'c1': {'c0'}, 'c2': {'c0'}, 'c3': {'c0', 'c1', 'c2'}}, 'c3', ('c1', 'c2', 'c3')),
        )
        violations = []
        loss_checks = 0
        for case_idx in range(300):
            ancestors, head, commits = dags[case_idx % len(dags)]
            events = []
            # Guarantee at least one chain of reviews reaching head so we exercise the gate past trivial chain gaps.
            mid = commits[0]
            events.append({
                'kind': 'review', 'name': 'p/1', 'session': rng.choice(('S1', 'S2')),
                'since': 'c0', 'to': mid, 'angle': rng.choice(('all', 'all', 'Security')),
                'status': rng.choice((None, None, 'incomplete')),
                'rows': [(fid, *ori) for fid in ('F-1', 'F-2')
                         if (ori := rng.choice(ORIENTATIONS)) is not None],
            })
            for idx in range(2, rng.randint(4, 6)):
                kind = rng.choice(('review', 'review', 'reproduce', 'plan'))
                if kind == 'plan':
                    replace = rng.random() < 0.25
                    fids = [f for f in ('F-1', 'F-2') if rng.random() < 0.5]
                    events.append({'kind': 'plan', 'findings': fids, 'replace': replace})
                elif kind == 'reproduce':
                    fids = [f for f in ('F-1', 'F-2') if rng.random() < 0.7] or ['F-1']
                    events.append({
                        'kind': 'reproduce', 'name': f'p/{idx}', 'to': rng.choice(commits),
                        'verdicts': [(f, rng.choice(('CONFIRMED', 'FALSE-POSITIVE', 'UNVERIFIED'))) for f in fids],
                        'declined': rng.random() < 0.1,
                    })
                else:
                    to = rng.choice(commits)
                    since = rng.choice(('c0', 'c0', mid))
                    rows = [(fid, *ori) for fid in ('F-1', 'F-2')
                            if (ori := rng.choice(ORIENTATIONS)) is not None]
                    events.append({
                        'kind': 'review', 'name': f'p/{idx}', 'session': rng.choice(('S1', 'S2', 'S3')),
                        'since': since, 'to': to, 'angle': rng.choice(('all', 'all', 'Security')),
                        'status': rng.choice((None, None, 'incomplete')),
                        'declined': rng.random() < 0.1,
                        'rows': rows,
                    })
            # End with a clean whole-range pass at head so chain_problems reaches the finding & second-read checks.
            final_name = f'p/{len(events) + 1}'
            final_since = rng.choice(('c0', mid, commits[-2]))
            final_rows = [(fid, *rng.choice((('CONFIRMED', 'fixed'), ('FALSE-POSITIVE', 'dismissed'),
                                             ('CONFIRMED', 'follow-up'), ('CONFIRMED', 'dismissed'))))
                          for fid in ('F-1', 'F-2') if rng.random() < 0.8]
            events.append({
                'kind': 'review', 'name': final_name, 'session': rng.choice(('S1', 'S2', 'S3')),
                'since': final_since, 'to': head, 'angle': 'all', 'rows': final_rows,
            })
            intact = self.fixture.evaluate(ancestors, 'c0', head, events, [final_name])
            if not intact:
                continue
            report_events = [ev for ev in events if ev['kind'] in ('review', 'reproduce') and not ev.get('declined')]
            planned_fids = set()
            for ev in events:
                if ev['kind'] == 'plan':
                    if ev.get('replace'):
                        planned_fids = set(ev.get('findings', ()))
                    else:
                        planned_fids.update(ev.get('findings', ()))
            names = [ev['name'] for ev in report_events]
            subsets = [(n,) for n in names] + list(combinations(names, 2))
            for lost_names in subsets:
                surviving_fids = set(planned_fids)
                all_fids = set(planned_fids)
                for other in report_events:
                    fids = ({r[0] for r in other.get('rows', ())} if other['kind'] == 'review'
                            else set(other.get('assigned', [f for f, _ in other.get('verdicts', ())])))
                    all_fids |= fids
                    if other['name'] not in lost_names:
                        surviving_fids |= fids
                only_lost_review_knew = (
                    any(ev['kind'] == 'review' and ev['name'] in lost_names for ev in report_events)
                    and not (all_fids <= surviving_fids)
                )
                after = self.fixture.evaluate(ancestors, 'c0', head, events, [final_name],
                                              lose=[(n, 'deleted') for n in lost_names])
                if not after and not only_lost_review_knew:
                    violations.append((case_idx, lost_names, intact, events))
                loss_checks += 1
        self.assertEqual(violations[:3], [], f'{len(violations)} fuzz monotonicity violations: {violations[:3]}')
        self.assertGreaterEqual(loss_checks, 1500)

    @staticmethod
    def settlement_gap_scenarios():
        diamond3 = {'c1': {'c0'}, 'c2': {'c0'}, 'c3': {'c0', 'c1', 'c2'}}
        diamond_drop = {'c1': {'c0'}, 'c2': {'c0'}, 'cd': {'c0', 'c1'}, 'c3': {'c0', 'c1', 'c2'}}
        fork = {'c1': {'c0'}, 'c2': {'c0'}, 'c3': {'c0'}, 'c4': {'c0', 'c1', 'c2', 'c3'}}
        drop0 = {'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'cd': {'c0'}}
        drop1 = {'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'cd': {'c0', 'c1'}}
        drop2 = {'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'c3': {'c0', 'c1', 'c2'}, 'cd': {'c0', 'c1'}}
        kept2 = {'c1': {'c0'}, 'c2': {'c0', 'c1'}}
        kept3 = {'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'c3': {'c0', 'c1', 'c2'}}
        kept4 = {'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'c3': {'c0', 'c1', 'c2'}, 'c4': {'c0', 'c1', 'c2', 'c3'}}
        return (
            ('diamond_paired_review', diamond3, 'c3', ['p/4'], ('p/2', 'p/3b'), [
                {'kind': 'review', 'name': 'p/0', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                {'kind': 'review', 'name': 'p/1', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                {'kind': 'review', 'name': 'p/2', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/3', 'to': 'c2', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'reproduce', 'name': 'p/3b', 'to': 'c1', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                {'kind': 'review', 'name': 'p/4', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('diamond_paired_repro', diamond3, 'c3', ['p/4'], ('p/2', 'p/3b'), [
                {'kind': 'review', 'name': 'p/0', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                {'kind': 'review', 'name': 'p/1', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                {'kind': 'reproduce', 'name': 'p/2', 'to': 'c1', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'reproduce', 'name': 'p/3', 'to': 'c2', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'reproduce', 'name': 'p/3b', 'to': 'c1', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                {'kind': 'review', 'name': 'p/4', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('lost_review_clears_followup', kept4, 'c4', ['p/6'], ('p/1', 'p/3'), [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'CONFIRMED', 'follow-up')]},
                {'kind': 'reproduce', 'name': 'p/2', 'to': 'c1', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S3', 'since': 'c0', 'to': 'c2', 'angle': 'Security',
                 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
                {'kind': 'review', 'name': 'p/4', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/5', 'to': 'c3', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/6', 'session': 'S2', 'since': 'c0', 'to': 'c4', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('diamond_drop_blocker_unverified', diamond_drop, 'c3', ['p/8'], ('p/6',), [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
                {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': 'cd', 'rows': [('F-1', 'UNVERIFIED', 'comment')]},
                {'kind': 'review', 'name': 'p/6', 'session': 'S1', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
                {'kind': 'reproduce', 'name': 'p/7', 'to': 'c2', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'review', 'name': 'p/8', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('confirmed_dismissed_stripped_target', kept2, 'c2', ['p/4'], ('p/2',), [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'CONFIRMED', 'dismissed')]},
                {'kind': 'reproduce', 'name': 'p/2', 'to': 'c1', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                {'kind': 'reproduce', 'name': 'p/3', 'to': 'c1', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/4', 'session': 'S1', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('confirmed_dismissed_stripped_blocker', kept3, 'c3', ['p/5'], ('p/2',), [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'CONFIRMED', 'dismissed')]},
                {'kind': 'reproduce', 'name': 'p/2', 'to': 'c1', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/4', 'to': 'c2', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/5', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('diamond_confirmed_dismissed_reopened_via_other_commit_unv_fp_c2', diamond3, 'c3', ['p/5'], ('p/2',), [
                {'kind': 'review', 'name': 'p/1', 'session': 'S2', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'CONFIRMED', 'dismissed')]},
                {'kind': 'reproduce', 'name': 'p/2', 'to': 'c2', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                {'kind': 'reproduce', 'name': 'p/3', 'to': 'c2', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'reproduce', 'name': 'p/4', 'to': 'c1', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'review', 'name': 'p/5', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
            ]),
            ('diamond_confirmed_dismissed_reopened_via_other_commit_unv_fp_c1', diamond3, 'c3', ['p/5'], ('p/2',), [
                {'kind': 'review', 'name': 'p/1', 'session': 'S2', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'CONFIRMED', 'dismissed')]},
                {'kind': 'reproduce', 'name': 'p/2', 'to': 'c1', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                {'kind': 'reproduce', 'name': 'p/3', 'to': 'c2', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'reproduce', 'name': 'p/4', 'to': 'c1', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'review', 'name': 'p/5', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
            ]),
            ('dropped_target_settled_started_commit_defers_early_lost_review', drop1, 'c2', ['p/6'], ('p/3', 'p/5'), [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'UNVERIFIED', 'dismissed')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S1', 'since': 'c0', 'to': 'cd', 'rows': [('F-1', 'UNVERIFIED', 'follow-up')]},
                {'kind': 'review', 'name': 'p/4', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'follow-up')]},
                {'kind': 'reproduce', 'name': 'p/5', 'to': 'cd', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/6', 'session': 'S1', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
            ]),
            ('diamond_blocker_confirmed_repro_reopens_target_via_unv', diamond3, 'c3', ['p/7'], ('p/3',), [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'CONFIRMED', 'dismissed')]},
                {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'dismissed')]},
                {'kind': 'reproduce', 'name': 'p/3', 'to': 'c2', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                {'kind': 'reproduce', 'name': 'p/4', 'to': 'c1', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'reproduce', 'name': 'p/5', 'to': 'c2', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'reproduce', 'name': 'p/6', 'to': 'c1', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                {'kind': 'review', 'name': 'p/7', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
            ]),
            ('linear_lost_settling_review_before_unv_repro_backdates_opened_at', kept3, 'c3', ['p/5'], ('p/1',), [
                {'kind': 'review', 'name': 'p/0', 'session': 'S2', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                {'kind': 'review', 'name': 'p/1', 'session': 'S2', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
                {'kind': 'reproduce', 'name': 'p/2', 'to': 'c1', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S1', 'since': 'c0', 'to': 'c2', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/4', 'to': 'c1', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/5', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('linear4_lost_sole_confirm_before_late_unv_review', kept4, 'c4', ['p/5'], ('p/0c', 'p/1'), [
                {'kind': 'review', 'name': 'p/0a', 'session': 'S3', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'UNVERIFIED', 'comment')]},
                {'kind': 'reproduce', 'name': 'p/0c', 'to': 'c1', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                {'kind': 'review', 'name': 'p/0', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'UNVERIFIED', 'comment')]},
                {'kind': 'reproduce', 'name': 'p/1', 'to': 'c2', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/1b', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
                {'kind': 'review', 'name': 'p/2', 'session': 'S1', 'since': 'c0', 'to': 'c3', 'rows': []},
                {'kind': 'review', 'name': 'p/4', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'UNVERIFIED', 'comment')]},
                {'kind': 'review', 'name': 'p/5', 'session': 'S2', 'since': 'c0', 'to': 'c4', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
            ]),
            ('fork_triple_loss_cross_commit_unv_repro', fork, 'c4', ['p/6'], ('p/1', 'p/3', 'p/5b'), [
                {'kind': 'review', 'name': 'p/0a', 'session': 'S3', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
                {'kind': 'review', 'name': 'p/1', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'UNVERIFIED', 'comment')]},
                {'kind': 'reproduce', 'name': 'p/3', 'to': 'c3', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'review', 'name': 'p/2', 'session': 'S1', 'since': 'c0', 'to': 'c4', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/4', 'to': 'c2', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'reproduce', 'name': 'p/5', 'to': 'c1', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'reproduce', 'name': 'p/5b', 'to': 'c1', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                {'kind': 'review', 'name': 'p/6', 'session': 'S2', 'since': 'c0', 'to': 'c4', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('diamond_clean_blocker_repro_suppressed_by_target_review_fp_c2', diamond3, 'c3', ['p/6'], ('p/3',), [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': []},
                {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'dismissed')]},
                {'kind': 'reproduce', 'name': 'p/3', 'to': 'c2', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                {'kind': 'reproduce', 'name': 'p/4', 'to': 'c1', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'reproduce', 'name': 'p/5', 'to': 'c2', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'review', 'name': 'p/6', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
            ]),
            ('diamond_clean_blocker_repro_suppressed_by_target_review_fp_c1', diamond3, 'c3', ['p/6'], ('p/3',), [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': []},
                {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'dismissed')]},
                {'kind': 'reproduce', 'name': 'p/3', 'to': 'c1', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                {'kind': 'reproduce', 'name': 'p/4', 'to': 'c1', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'reproduce', 'name': 'p/5', 'to': 'c2', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'review', 'name': 'p/6', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
            ]),
            ('diamond_late_collected_incomparable_settle_before_reopen', diamond3, 'c3', ['p/5'], ('p/1',), [
                {'kind': 'review', 'name': 'p/0', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S1', 'since': 'c0', 'to': 'c3', 'rows': []},
                {'kind': 'review', 'name': 'p/1', 'session': 'S3', 'since': 'c0', 'to': 'c1', 'angle': 'Security',
                 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
                {'kind': 'reproduce', 'name': 'p/2', 'to': 'c2', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'reproduce', 'name': 'p/4', 'to': 'c2', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/5', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('drop2_lost_repro_on_dropped_commit_feeds_target_unv', drop2, 'c3', ['p/6'], ('p/1', 'p/4'), [
                {'kind': 'review', 'name': 'p/0', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                {'kind': 'review', 'name': 'p/1', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
                {'kind': 'reproduce', 'name': 'p/2', 'to': 'c2', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'reproduce', 'name': 'p/4', 'to': 'cd', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S1', 'since': 'c0', 'to': 'c3', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/5', 'to': 'c2', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'review', 'name': 'p/6', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('drop2_lost_angle_on_dropped_commit_feeds_target_unv', drop2, 'c3', ['p/6'], ('p/1', 'p/4'), [
                {'kind': 'review', 'name': 'p/0', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                {'kind': 'review', 'name': 'p/1', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
                {'kind': 'reproduce', 'name': 'p/2', 'to': 'c2', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'review', 'name': 'p/4', 'session': 'S3', 'since': 'c0', 'to': 'cd', 'angle': 'Security',
                 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S1', 'since': 'c0', 'to': 'c3', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/5', 'to': 'c2', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'review', 'name': 'p/6', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('p2_1a_diamond_drop_cross_commit_followup_defers_dropped_target', diamond_drop, 'c3', ['p/7'], ('p/4', 'p/6'), [
                {'kind': 'review', 'name': 'p/1', 'session': 'S3', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
                {'kind': 'review', 'name': 'p/2', 'session': 'S4', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'follow-up')]},
                {'kind': 'reproduce', 'name': 'p/3', 'to': 'c1', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/4', 'session': 'S1', 'since': 'c0', 'to': 'cd', 'rows': [('F-1', 'UNVERIFIED', 'follow-up')]},
                {'kind': 'review', 'name': 'p/5', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/6', 'to': 'cd', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/7', 'session': 'S1', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('p2_1b_diamond3_blocker_unv_settlement_cross_commit', diamond3, 'c3', ['p/5'], ('p/2b', 'p/4'), [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'UNVERIFIED', 'comment')]},
                {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
                {'kind': 'reproduce', 'name': 'p/2b', 'to': 'c2', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'reproduce', 'name': 'p/3', 'to': 'c1', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'reproduce', 'name': 'p/4', 'to': 'c2', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/5', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
            ]),
            ('p2_1c_drop0_triple_loss_lost_clear_on_later_started_commit', drop0, 'c2', ['p/6'], ('p/1', 'p/3', 'p/5'), [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'cd', 'rows': [('F-1', 'UNVERIFIED', 'follow-up')]},
                {'kind': 'review', 'name': 'p/2', 'session': 'S3', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                {'kind': 'reproduce', 'name': 'p/3', 'to': 'c1', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                {'kind': 'review', 'name': 'p/4', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/5', 'to': 'cd', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/6', 'session': 'S1', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('p2_2a_fork_lost_blocker_review_no_sticky_followup_leak', fork, 'c4', ['p/6'], ('p/3', 'p/4b'), [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
                {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
                {'kind': 'review', 'name': 'p/3', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/4', 'to': 'c2', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/4b', 'session': 'S3', 'since': 'c0', 'to': 'c3', 'angle': 'Security',
                 'rows': [('F-1', 'CONFIRMED', 'follow-up')]},
                {'kind': 'reproduce', 'name': 'p/5', 'to': 'c1', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'review', 'name': 'p/6', 'session': 'S2', 'since': 'c0', 'to': 'c4', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
            ('p2_2b_diamond3_cross_commit_confirmed_to_unv_clears_followup', diamond3, 'c3', ['p/5'], ('p/2', 'p/4b'), [
                {'kind': 'review', 'name': 'p/0', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': []},
                {'kind': 'review', 'name': 'p/1', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': [('F-1', 'CONFIRMED', 'follow-up')]},
                {'kind': 'review', 'name': 'p/2', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
                {'kind': 'reproduce', 'name': 'p/3', 'to': 'c1', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'reproduce', 'name': 'p/4', 'to': 'c2', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'reproduce', 'name': 'p/4b', 'to': 'c1', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                {'kind': 'review', 'name': 'p/5', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
            ]),
            ('p2_3_diamond3_lost_target_repro_settles_blocker_unv', diamond3, 'c3', ['p/5'], ('p/2b', 'p/4b'), [
                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'CONFIRMED', 'comment')]},
                {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': []},
                {'kind': 'reproduce', 'name': 'p/2b', 'to': 'c2', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                {'kind': 'reproduce', 'name': 'p/3', 'to': 'c1', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'reproduce', 'name': 'p/4', 'to': 'c2', 'verdicts': [('F-1', 'CONFIRMED')]},
                {'kind': 'reproduce', 'name': 'p/4b', 'to': 'c2', 'verdicts': [('F-1', 'UNVERIFIED')]},
                {'kind': 'review', 'name': 'p/5', 'session': 'S2', 'since': 'c0', 'to': 'c3', 'rows': [('F-1', 'CONFIRMED', 'fixed')]},
            ]),
        )

    def test_settlement_gap_loss_modes_and_fresh_controls(self):
        """Each settlement-gap repro rejects for a missing second read under deleted, emptied, and corrupt loss while
        fresh-session reads pass."""
        for label, ancestors, head, review_by, lost_names, events in self.settlement_gap_scenarios():
            intact = self.fixture.evaluate(ancestors, 'c0', head, events, review_by)
            self.assertTrue(any('no other session read the whole change' in p for p in intact),
                            f'{label} must refuse intact for missing second read: {intact}')
            fresh = events[:-1] + [dict(events[-1], session='S9')]
            for how in ('deleted', 'emptied', 'corrupt'):
                lose = [(name, how) for name in lost_names]
                after = self.fixture.evaluate(ancestors, 'c0', head, events, review_by, lose=lose)
                self.assertTrue(
                    any('no other session read the whole change' in p for p in after),
                    f'{label} failed open under {how} loss of {lost_names}: {after}')
                self.assertEqual(
                    self.fixture.evaluate(ancestors, 'c0', head, fresh, review_by, lose=lose), [],
                    f'{label} fresh-session control falsely refused under {how} loss of {lost_names}')
        # Lost FALSE-POSITIVE reproduce stripping CONFIRMED dismissed before a readable CONFIRMED reproduce must still
        # refuse for `still_open` even when two independent clean full reads follow without listing F-1.
        kept2 = {'c1': {'c0'}, 'c2': {'c0', 'c1'}}
        still_open_events = [
            {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': 'c1', 'rows': [('F-1', 'CONFIRMED', 'dismissed')]},
            {'kind': 'reproduce', 'name': 'p/2', 'to': 'c1', 'verdicts': [('F-1', 'FALSE-POSITIVE')]},
            {'kind': 'reproduce', 'name': 'p/3', 'to': 'c2', 'verdicts': [('F-1', 'CONFIRMED')]},
            {'kind': 'review', 'name': 'p/4', 'session': 'S2', 'since': 'c0', 'to': 'c2', 'rows': []},
            {'kind': 'review', 'name': 'p/5', 'session': 'S3', 'since': 'c0', 'to': 'c2', 'rows': []},
        ]
        settled_control = still_open_events[:-1] + [dict(still_open_events[-1], rows=[('F-1', 'CONFIRMED', 'fixed')])]
        for how in ('deleted', 'emptied', 'corrupt'):
            after = self.fixture.evaluate(kept2, 'c0', 'c2', still_open_events, ['p/5'], lose=[('p/2', how)])
            self.assertTrue(any('F-1 is confirmed and still open' in p for p in after),
                            f'still_open lost FALSE-POSITIVE failed open under {how}: {after}')
            self.assertEqual(
                self.fixture.evaluate(kept2, 'c0', 'c2', settled_control, ['p/5'], lose=[('p/2', how)]), [],
                f'still_open settled control falsely refused under {how}')

    def test_diamond_dag_randomized_loss_sweep(self):
        """Deterministic randomized loss-sweep over diamond3, diamond4, diamond_drop, linear4, fork, and drop2 DAGs
        across single, paired, and triple deleted/emptied/corrupt losses, checking monotonicity and fresh-session
        acceptance."""
        rng = random.Random(20270102)
        dags = (
            ({'c1': {'c0'}, 'c2': {'c0'}, 'c3': {'c0', 'c1', 'c2'}}, 'c3', ('c1', 'c2', 'c3')),
            ({'c1': {'c0'}, 'c2': {'c0'}, 'c3': {'c0', 'c1'}, 'c4': {'c0', 'c1', 'c2', 'c3'}},
             'c4', ('c1', 'c2', 'c3', 'c4')),
            ({'c1': {'c0'}, 'c2': {'c0'}, 'cd': {'c0', 'c1'}, 'c3': {'c0', 'c1', 'c2'}},
             'c3', ('c1', 'c2', 'cd', 'c3')),
            ({'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'c3': {'c0', 'c1', 'c2'}, 'c4': {'c0', 'c1', 'c2', 'c3'}},
             'c4', ('c1', 'c2', 'c3', 'c4')),
            ({'c1': {'c0'}, 'c2': {'c0'}, 'c3': {'c0'}, 'c4': {'c0', 'c1', 'c2', 'c3'}},
             'c4', ('c1', 'c2', 'c3', 'c4')),
            ({'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'c3': {'c0', 'c1', 'c2'}, 'cd': {'c0', 'c1'}},
             'c3', ('c1', 'c2', 'cd', 'c3')),
        )
        modes = ('deleted', 'emptied', 'corrupt')
        violations = []
        fresh_false_refusals = []
        loss_checks = 0
        for case_idx in range(480):
            ancestors, head, commits = dags[case_idx % len(dags)]
            fids_pool = ('F-1',) if case_idx % 2 == 0 else ('F-1', 'F-2')
            events = []
            first_commit = commits[0]
            events.append({
                'kind': 'review', 'name': 'p/1', 'session': rng.choice(('S1', 'S2')),
                'since': 'c0', 'to': first_commit, 'angle': rng.choice(('all', 'all', 'Security')),
                'rows': [(fid, *ori) for fid in fids_pool if (ori := rng.choice(ORIENTATIONS)) is not None],
            })
            repro_prob = 0.65 if case_idx % 3 == 0 else 0.45
            for idx in range(2, rng.randint(5, 8)):
                if rng.random() < repro_prob:
                    fids = [f for f in fids_pool if rng.random() < 0.75] or ['F-1']
                    events.append({
                        'kind': 'reproduce', 'name': f'p/{idx}', 'to': rng.choice(commits),
                        'verdicts': [(f, rng.choice(('CONFIRMED', 'FALSE-POSITIVE', 'UNVERIFIED'))) for f in fids],
                    })
                else:
                    to = rng.choice(commits)
                    since = rng.choice(('c0', 'c0', first_commit))
                    events.append({
                        'kind': 'review', 'name': f'p/{idx}', 'session': rng.choice(('S1', 'S2', 'S3')),
                        'since': since, 'to': to, 'angle': rng.choice(('all', 'all', 'Security')),
                        'rows': [(fid, *ori) for fid in fids_pool if (ori := rng.choice(ORIENTATIONS)) is not None],
                    })
            final_name = f'p/{len(events) + 1}'
            final_rows = [(fid, *rng.choice((('CONFIRMED', 'fixed'), ('FALSE-POSITIVE', 'dismissed'))))
                          for fid in fids_pool]
            events.append({
                'kind': 'review', 'name': final_name, 'session': rng.choice(('S1', 'S2', 'S3')),
                'since': 'c0', 'to': head, 'angle': 'all', 'rows': final_rows,
            })

            # Fresh independent full-read control at head must stay accepted under loss of earlier reports.
            fresh_events = events[:-1] + [dict(events[-1], session='S4')]
            if not self.fixture.evaluate(ancestors, 'c0', head, fresh_events, [final_name]):
                earlier_names = [ev['name'] for ev in fresh_events[:-1]]
                sample_k = min(len(earlier_names), 3 if case_idx % 3 == 0 else 2)
                subset = tuple(rng.sample(earlier_names, sample_k))
                how = modes[case_idx % len(modes)]
                if self.fixture.evaluate(ancestors, 'c0', head, fresh_events, [final_name],
                                         lose=[(n, how) for n in subset]):
                    fresh_false_refusals.append((case_idx, subset, how, fresh_events))

            intact = self.fixture.evaluate(ancestors, 'c0', head, events, [final_name])
            if not intact:
                continue
            names = [ev['name'] for ev in events]
            subsets = [(n,) for n in names] + list(combinations(names, 2))
            if len(names) >= 3:
                triples = list(combinations(names, 3))
                subsets += rng.sample(triples, min(4, len(triples)))
            for idx_sub, lost_names in enumerate(subsets):
                surviving_fids = set()
                all_fids = set()
                for ev in events:
                    fids = ({r[0] for r in ev.get('rows', ())} if ev['kind'] == 'review'
                            else set(ev.get('assigned', [f for f, _ in ev.get('verdicts', ())])))
                    all_fids |= fids
                    if ev['name'] not in lost_names:
                        surviving_fids |= fids
                only_lost_review_knew = (
                    any(ev['kind'] == 'review' and ev['name'] in lost_names for ev in events)
                    and not (all_fids <= surviving_fids)
                )
                how = modes[(case_idx + idx_sub) % len(modes)]
                after = self.fixture.evaluate(ancestors, 'c0', head, events, [final_name],
                                              lose=[(n, how) for n in lost_names])
                if not after and not only_lost_review_knew:
                    violations.append((case_idx, lost_names, how, intact, events))
                loss_checks += 1
        self.assertEqual(fresh_false_refusals[:3], [], f'Fresh-session false refusals: {fresh_false_refusals[:3]}')
        self.assertEqual(violations[:3], [], f'{len(violations)} diamond fuzz violations: {violations[:3]}')
        self.assertGreaterEqual(loss_checks, 3200)

    def test_settlement_and_clear_family_enumerative_fuzz(self):
        """Enumerate combinations of blocker vs target, CONFIRMED/FALSE-POSITIVE/UNVERIFIED, dropped commits,
        diamond/linear/fork/drop2 DAGs, lost settling reviews/reproduces, and lost clears against intact evaluation and
        fresh-session controls across deleted, emptied, and corrupt loss modes."""
        linear3 = {'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'c3': {'c0', 'c1', 'c2'}}
        linear4 = {'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'c3': {'c0', 'c1', 'c2'}, 'c4': {'c0', 'c1', 'c2', 'c3'}}
        diamond3 = {'c1': {'c0'}, 'c2': {'c0'}, 'c3': {'c0', 'c1', 'c2'}}
        diamond4 = {'c1': {'c0'}, 'c2': {'c0'}, 'c3': {'c0', 'c1'}, 'c4': {'c0', 'c1', 'c2', 'c3'}}
        diamond_drop = {'c1': {'c0'}, 'c2': {'c0'}, 'cd': {'c0', 'c1'}, 'c3': {'c0', 'c1', 'c2'}}
        fork = {'c1': {'c0'}, 'c2': {'c0'}, 'c3': {'c0'}, 'c4': {'c0', 'c1', 'c2', 'c3'}}
        drop0 = {'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'cd': {'c0'}}
        drop1 = {'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'cd': {'c0', 'c1'}}
        drop2 = {'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'c3': {'c0', 'c1', 'c2'}, 'cd': {'c0', 'c1'}}
        modes = ('deleted', 'emptied', 'corrupt')
        violations = []
        fresh_false_refusals = []
        checks = 0

        # Family 1: lost clear of CONFIRMED dismissed (via FALSE-POSITIVE reproduce at blocker/target/other) or
        # follow-up/CONFIRMED dismissed (via settling review before direct target CONFIRMED), reopened by
        # CONFIRMED/UNVERIFIED across linear, diamond, fork, and dropped DAGs with optional clean blocker / later
        # blocker settlement.
        for dag_name, anc, head, c_b, c_t, c_o in (
            ('diamond3', diamond3, 'c3', 'c1', 'c2', 'c3'),
            ('diamond4', diamond4, 'c4', 'c1', 'c2', 'c3'),
            ('diamond_drop', diamond_drop, 'c3', 'c1', 'c2', 'cd'),
            ('fork', fork, 'c4', 'c1', 'c2', 'c3'),
            ('linear3', linear3, 'c3', 'c1', 'c2', 'c3'),
            ('linear4', linear4, 'c4', 'c1', 'c3', 'c2'),
            ('drop0', drop0, 'c2', 'c1', 'c2', 'cd'),
            ('drop1', drop1, 'c2', 'c1', 'c2', 'cd'),
            ('drop2', drop2, 'c3', 'c1', 'c2', 'cd'),
        ):
            for blocker_rows in ([('F-1', 'CONFIRMED', 'dismissed')], []):
                for fp_at in (c_b, c_t, c_o):
                    for conf_at in (c_b, c_t, c_o):
                        for target_repro in ('UNVERIFIED', 'CONFIRMED', None):
                            for blocker_settle in ('fp_repro', 'fix_review', None):
                                evs = [
                                    {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': c_b,
                                     'rows': blocker_rows},
                                    {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': c_t,
                                     'rows': [('F-1', 'CONFIRMED', 'dismissed')]},
                                    {'kind': 'reproduce', 'name': 'p/3', 'to': fp_at,
                                     'verdicts': [('F-1', 'FALSE-POSITIVE')]},
                                    {'kind': 'reproduce', 'name': 'p/4', 'to': conf_at,
                                     'verdicts': [('F-1', 'CONFIRMED')]},
                                ]
                                if target_repro is not None:
                                    evs.append({'kind': 'reproduce', 'name': 'p/5', 'to': c_t,
                                                'verdicts': [('F-1', target_repro)]})
                                if blocker_settle == 'fp_repro':
                                    evs.append({'kind': 'reproduce', 'name': 'p/6', 'to': c_b,
                                                'verdicts': [('F-1', 'FALSE-POSITIVE')]})
                                elif blocker_settle == 'fix_review':
                                    evs.append({'kind': 'review', 'name': 'p/6', 'session': 'S1', 'since': 'c0', 'to': c_b,
                                                'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]})
                                evs.append({'kind': 'review', 'name': 'p/7', 'session': 'S2', 'since': 'c0', 'to': head,
                                            'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]})
                                intact = self.fixture.evaluate(anc, 'c0', head, evs, ['p/7'])
                                if not intact:
                                    continue
                                fresh = evs[:-1] + [dict(evs[-1], session='S9')]
                                lose_sets = [('p/3',), ('p/4',), ('p/3', 'p/4')]
                                if blocker_settle == 'fp_repro':
                                    lose_sets.append(('p/3', 'p/6'))
                                for lose_spec in lose_sets:
                                    how = modes[checks % 3]
                                    lose = [(n, how) for n in lose_spec]
                                    after = self.fixture.evaluate(anc, 'c0', head, evs, ['p/7'], lose=lose)
                                    checks += 1
                                    if not after:
                                        violations.append(('clear_fp', dag_name, bool(blocker_rows), fp_at, conf_at,
                                                           target_repro, blocker_settle, lose_spec, how, intact))
                                    if self.fixture.evaluate(anc, 'c0', head, fresh, ['p/7'], lose=lose):
                                        fresh_false_refusals.append(('clear_fp', dag_name, lose_spec, how))

            # Direct lost review clear of follow-up / CONFIRMED dismissed before target CONFIRMED reproduce.
            for prot in (('CONFIRMED', 'follow-up'), ('CONFIRMED', 'dismissed')):
                for clear_kind in ('rev_fp', 'rev_fixed'):
                    for clear_at in (c_b, c_t, c_o):
                        clear_rows = ([('F-1', 'FALSE-POSITIVE', 'dismissed')] if clear_kind == 'rev_fp'
                                      else [('F-1', 'CONFIRMED', 'fixed')])
                        evs = [
                            {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': c_b,
                             'rows': [('F-1', *prot)]},
                            {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': c_t, 'rows': []},
                            {'kind': 'review', 'name': 'p/3', 'session': 'S3', 'since': 'c0', 'to': clear_at,
                             'angle': 'Security', 'rows': clear_rows},
                            {'kind': 'reproduce', 'name': 'p/4', 'to': c_t, 'verdicts': [('F-1', 'CONFIRMED')]},
                            {'kind': 'review', 'name': 'p/5', 'session': 'S2', 'since': 'c0', 'to': head,
                             'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]},
                        ]
                        intact = self.fixture.evaluate(anc, 'c0', head, evs, ['p/5'])
                        if not intact:
                            continue
                        fresh = evs[:-1] + [dict(evs[-1], session='S9')]
                        how = modes[checks % 3]
                        lose = [('p/3', how)]
                        after = self.fixture.evaluate(anc, 'c0', head, evs, ['p/5'], lose=lose)
                        checks += 1
                        if not after:
                            violations.append(('clear_rev', dag_name, prot, clear_kind, clear_at, how, intact))
                        if self.fixture.evaluate(anc, 'c0', head, fresh, ['p/5'], lose=lose):
                            fresh_false_refusals.append(('clear_rev', dag_name, prot, clear_kind, clear_at, how))

        # Family 2: lost settling review (CONFIRMED fixed / FALSE-POSITIVE dismissed) or FALSE-POSITIVE reproduce
        # before an optional UNVERIFIED reproduce + intervening valid second read + later opener (CONFIRMED repro,
        # CONFIRMED/UNVERIFIED review, or cross-commit CONFIRMED -> UNVERIFIED) across linear, diamond, fork, and
        # dropped DAGs (including out-of-order collection on incomparable commits and dropped-commit feeders).
        for dag_name, anc, head, c_b, c_t, c_mid, c_other in (
            ('linear3', linear3, 'c3', None, 'c1', 'c2', 'c2'),
            ('linear4', linear4, 'c4', 'c1', 'c2', 'c3', 'c3'),
            ('diamond3', diamond3, 'c3', 'c1', 'c2', 'c3', 'c1'),
            ('diamond4', diamond4, 'c4', 'c1', 'c2', 'c4', 'c3'),
            ('diamond_drop', diamond_drop, 'c3', 'c1', 'c2', 'c3', 'cd'),
            ('fork', fork, 'c4', 'c1', 'c2', 'c4', 'c3'),
            ('drop0', drop0, 'c2', None, 'c1', 'c2', 'cd'),
            ('drop1', drop1, 'c2', None, 'c1', 'c2', 'cd'),
            ('drop2', drop2, 'c3', 'c1', 'c2', 'c3', 'cd'),
        ):
            settle_commits = tuple(dict.fromkeys((c_t, c_other) + ((c_b,) if c_b else ())))
            for open0 in (('CONFIRMED', 'comment'), ('UNVERIFIED', 'comment'), None):
                for settle_kind in ('rev_fixed', 'rev_fp', 'repro_fp'):
                    for settle_at in settle_commits:
                        for mid_repro in ('UNVERIFIED', None):
                            for late_kind in ('repro_conf', 'rev_conf', 'rev_unv', 'xcommit_unv'):
                                evs = []
                                if c_b is not None:
                                    evs.append({'kind': 'review', 'name': 'p/0b', 'session': 'S3', 'since': 'c0',
                                                'to': c_b, 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]})
                                if open0 is not None:
                                    evs.append({'kind': 'review', 'name': 'p/0', 'session': 'S2', 'since': 'c0',
                                                'to': c_t, 'rows': [('F-1', *open0)]})
                                if settle_kind == 'rev_fixed':
                                    settle_ev = {'kind': 'review', 'name': 'p/1', 'session': 'S2', 'since': 'c0',
                                                 'to': settle_at, 'rows': [('F-1', 'CONFIRMED', 'fixed')]}
                                elif settle_kind == 'rev_fp':
                                    settle_ev = {'kind': 'review', 'name': 'p/1', 'session': 'S2', 'since': 'c0',
                                                 'to': settle_at, 'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]}
                                else:
                                    settle_ev = {'kind': 'reproduce', 'name': 'p/1', 'to': settle_at,
                                                 'verdicts': [('F-1', 'FALSE-POSITIVE')]}
                                mid_ev = {'kind': 'review', 'name': 'p/3', 'session': 'S1', 'since': 'c0',
                                          'to': c_mid, 'rows': []}
                                if settle_at != c_t and checks % 2 == 1:
                                    # Out-of-order collection: valid read at `c_mid` collected before settling entry.
                                    evs.append(mid_ev)
                                    evs.append(settle_ev)
                                    if mid_repro is not None:
                                        evs.append({'kind': 'reproduce', 'name': 'p/2', 'to': c_t,
                                                    'verdicts': [('F-1', mid_repro)]})
                                else:
                                    evs.append(settle_ev)
                                    if mid_repro is not None:
                                        evs.append({'kind': 'reproduce', 'name': 'p/2', 'to': c_t,
                                                    'verdicts': [('F-1', mid_repro)]})
                                    evs.append(mid_ev)
                                if late_kind == 'repro_conf':
                                    evs.append({'kind': 'reproduce', 'name': 'p/4', 'to': c_t,
                                                'verdicts': [('F-1', 'CONFIRMED')]})
                                elif late_kind == 'rev_conf':
                                    evs.append({'kind': 'review', 'name': 'p/4', 'session': 'S2', 'since': 'c0',
                                                'to': c_t, 'rows': [('F-1', 'CONFIRMED', 'comment')]})
                                elif late_kind == 'rev_unv':
                                    evs.append({'kind': 'review', 'name': 'p/4', 'session': 'S2', 'since': 'c0',
                                                'to': c_t, 'rows': [('F-1', 'UNVERIFIED', 'comment')]})
                                else:
                                    evs.append({'kind': 'reproduce', 'name': 'p/4a', 'to': c_other,
                                                'verdicts': [('F-1', 'CONFIRMED')]})
                                    evs.append({'kind': 'reproduce', 'name': 'p/4', 'to': c_t,
                                                'verdicts': [('F-1', 'UNVERIFIED')]})
                                    if c_other == c_b:
                                        evs.append({'kind': 'reproduce', 'name': 'p/4b', 'to': c_b,
                                                    'verdicts': [('F-1', 'FALSE-POSITIVE')]})
                                evs.append({'kind': 'review', 'name': 'p/5', 'session': 'S2', 'since': 'c0',
                                            'to': head, 'rows': [('F-1', 'CONFIRMED', 'fixed')]})
                                intact = self.fixture.evaluate(anc, 'c0', head, evs, ['p/5'])
                                if not intact:
                                    continue
                                fresh = evs[:-1] + [dict(evs[-1], session='S9')]
                                lose_specs = [('p/1',), ('p/1', 'p/4')]
                                if late_kind == 'xcommit_unv':
                                    lose_specs.append(('p/1', 'p/4a'))
                                for lose_spec in lose_specs:
                                    how = modes[checks % 3]
                                    lose = [(n, how) for n in lose_spec]
                                    after = self.fixture.evaluate(anc, 'c0', head, evs, ['p/5'], lose=lose)
                                    checks += 1
                                    if not after:
                                        violations.append(('settle', dag_name, open0, settle_kind, settle_at,
                                                           mid_repro, late_kind, lose_spec, how, intact))
                                    if self.fixture.evaluate(anc, 'c0', head, fresh, ['p/5'], lose=lose):
                                        fresh_false_refusals.append(('settle', dag_name, settle_kind, settle_at,
                                                                     late_kind, lose_spec, how))

        self.assertEqual(fresh_false_refusals[:3], [], f'Fresh-session false refusals: {fresh_false_refusals[:3]}')
        self.assertEqual(violations[:3], [], f'{len(violations)} enumerative family violations: {violations[:3]}')
        self.assertGreaterEqual(checks, 1800)

    def test_cross_commit_lost_report_differential_fuzz(self):
        """Cover the full class of cross-commit lost-report synthesis (issue #116 P2-1/P2-2/P2-3 families) via
        structured cross-commit enumeration plus an exact brute-force world-oracle differential fuzz over 10 DAG
        topologies, verifying zero fail-opens and zero fresh-session false refusals across deleted, emptied, and
        corrupt loss modes."""
        linear3 = {'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'c3': {'c0', 'c1', 'c2'}}
        linear4 = {'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'c3': {'c0', 'c1', 'c2'}, 'c4': {'c0', 'c1', 'c2', 'c3'}}
        diamond3 = {'c1': {'c0'}, 'c2': {'c0'}, 'c3': {'c0', 'c1', 'c2'}}
        diamond4 = {'c1': {'c0'}, 'c2': {'c0'}, 'c3': {'c0', 'c1'}, 'c4': {'c0', 'c1', 'c2', 'c3'}}
        fork = {'c1': {'c0'}, 'c2': {'c0'}, 'c3': {'c0'}, 'c4': {'c0', 'c1', 'c2', 'c3'}}
        drop0 = {'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'cd': {'c0'}}
        drop1 = {'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'cd': {'c0', 'c1'}}
        drop2 = {'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'c3': {'c0', 'c1', 'c2'}, 'cd': {'c0', 'c1'}}
        diamond_drop = {'c1': {'c0'}, 'c2': {'c0'}, 'cd': {'c0', 'c1'}, 'c3': {'c0', 'c1', 'c2'}}
        double_drop = {'c1': {'c0'}, 'c2': {'c0', 'c1'}, 'cd1': {'c0'}, 'cd2': {'c0', 'cd1'}}
        modes = ('deleted', 'emptied', 'corrupt')
        violations = []
        fresh_false_refusals = []
        family_checks = 0

        # Part A1 (P2-1 family): cross-commit blocker settlement (inherited follow-up or UNVERIFIED settlement) and
        # dropped-target deferral / lost clear on later started commits.
        for dag_name, anc, head, c_b, c_t, c_d in (
            ('diamond_drop', diamond_drop, 'c3', 'c1', 'c2', 'cd'),
            ('drop0', drop0, 'c2', 'c1', 'c2', 'cd'),
            ('drop1', drop1, 'c2', 'c1', 'c2', 'cd'),
            ('drop2', drop2, 'c3', 'c1', 'c2', 'cd'),
            ('double_drop', double_drop, 'c2', 'c1', 'c2', 'cd1'),
        ):
            for blocker_open in (('FALSE-POSITIVE', 'dismissed'), ('UNVERIFIED', 'comment'), ('CONFIRMED', 'comment')):
                for cross_disp in (('CONFIRMED', 'follow-up'), ('UNVERIFIED', 'follow-up'), ('FALSE-POSITIVE', 'dismissed')):
                    for blocker_repro in ('CONFIRMED', 'UNVERIFIED', 'FALSE-POSITIVE'):
                        evs = [
                            {'kind': 'review', 'name': 'p/1', 'session': 'S3', 'since': 'c0', 'to': c_b,
                             'rows': [('F-1', *blocker_open)]},
                            {'kind': 'review', 'name': 'p/2', 'session': 'S4', 'since': 'c0', 'to': c_t,
                             'rows': [('F-1', *cross_disp)]},
                            {'kind': 'reproduce', 'name': 'p/3', 'to': c_b, 'verdicts': [('F-1', blocker_repro)]},
                            {'kind': 'review', 'name': 'p/4', 'session': 'S1', 'since': 'c0', 'to': c_d,
                             'rows': [('F-1', 'UNVERIFIED', 'follow-up')]},
                            {'kind': 'review', 'name': 'p/5', 'session': 'S2', 'since': 'c0', 'to': head, 'rows': []},
                            {'kind': 'reproduce', 'name': 'p/6', 'to': c_d, 'verdicts': [('F-1', 'CONFIRMED')]},
                            {'kind': 'review', 'name': 'p/7', 'session': 'S1', 'since': 'c0', 'to': head,
                             'rows': [('F-1', 'CONFIRMED', 'fixed')]},
                        ]
                        intact = self.fixture.evaluate(anc, 'c0', head, evs, ['p/7'])
                        if not intact:
                            continue
                        fresh = evs[:-1] + [dict(evs[-1], session='S9')]
                        for lose_spec in (('p/4', 'p/6'), ('p/3', 'p/4', 'p/6')):
                            how = modes[family_checks % 3]
                            lose = [(n, how) for n in lose_spec]
                            after = self.fixture.evaluate(anc, 'c0', head, evs, ['p/7'], lose=lose)
                            family_checks += 1
                            if not after:
                                violations.append(('p2_1_drop', dag_name, blocker_open, cross_disp, blocker_repro,
                                                   lose_spec, how, intact))
                            if self.fixture.evaluate(anc, 'c0', head, fresh, ['p/7'], lose=lose):
                                fresh_false_refusals.append(('p2_1_drop', dag_name, lose_spec, how))

        # Part A2 (P2-2 & P2-3 families): cross-commit follow-up leak prevention, cross-commit CONFIRMED -> UNVERIFIED
        # reopen clearing follow-up, and lost held target reproduce settling a blocker's readable UNVERIFIED reproduce.
        for dag_name, anc, head, c_b, c_t, c_o in (
            ('diamond3', diamond3, 'c3', 'c1', 'c2', 'c1'),
            ('diamond4', diamond4, 'c4', 'c1', 'c2', 'c3'),
            ('fork', fork, 'c4', 'c1', 'c2', 'c3'),
            ('diamond_drop', diamond_drop, 'c3', 'c1', 'c2', 'cd'),
        ):
            for b_init in (('CONFIRMED', 'comment'), ('UNVERIFIED', 'comment'), ('FALSE-POSITIVE', 'dismissed'), None):
                for t_init in (('FALSE-POSITIVE', 'dismissed'), ('CONFIRMED', 'follow-up'), None):
                    for mid_kind in ('repro_fp', 'rev_fp', 'rev_clean'):
                        for opener_mode in ('direct', 'xcommit_unv'):
                            evs = [
                                {'kind': 'review', 'name': 'p/1', 'session': 'S1', 'since': 'c0', 'to': c_b,
                                 'rows': [('F-1', *b_init)] if b_init else []},
                                {'kind': 'review', 'name': 'p/2', 'session': 'S2', 'since': 'c0', 'to': c_t,
                                 'rows': [('F-1', *t_init)] if t_init else []},
                            ]
                            if mid_kind == 'repro_fp':
                                evs.append({'kind': 'reproduce', 'name': 'p/2b', 'to': c_t,
                                            'verdicts': [('F-1', 'FALSE-POSITIVE')]})
                            elif mid_kind == 'rev_fp':
                                evs.append({'kind': 'review', 'name': 'p/2b', 'session': 'S1', 'since': 'c0', 'to': c_b,
                                            'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]})
                            else:
                                evs.append({'kind': 'review', 'name': 'p/2b', 'session': 'S1', 'since': 'c0', 'to': c_b,
                                            'rows': []})
                            if opener_mode == 'direct':
                                evs.append({'kind': 'reproduce', 'name': 'p/3', 'to': c_b,
                                            'verdicts': [('F-1', 'UNVERIFIED')]})
                                evs.append({'kind': 'reproduce', 'name': 'p/4', 'to': c_t,
                                            'verdicts': [('F-1', 'CONFIRMED')]})
                                evs.append({'kind': 'review', 'name': 'p/4b', 'session': 'S3', 'since': 'c0', 'to': c_o,
                                            'angle': 'Security', 'rows': [('F-1', 'CONFIRMED', 'follow-up')]})
                                evs.append({'kind': 'reproduce', 'name': 'p/4c', 'to': c_b,
                                            'verdicts': [('F-1', 'CONFIRMED')]})
                                lose_specs = (('p/2b', 'p/4b'), ('p/2b', 'p/4'))
                            else:
                                evs.append({'kind': 'reproduce', 'name': 'p/3', 'to': c_b,
                                            'verdicts': [('F-1', 'CONFIRMED')]})
                                evs.append({'kind': 'reproduce', 'name': 'p/4', 'to': c_t,
                                            'verdicts': [('F-1', 'UNVERIFIED')]})
                                evs.append({'kind': 'reproduce', 'name': 'p/4b', 'to': c_b,
                                            'verdicts': [('F-1', 'FALSE-POSITIVE')]})
                                lose_specs = (('p/2b', 'p/4b'), ('p/2b', 'p/3'))
                            evs.append({'kind': 'review', 'name': 'p/5', 'session': 'S2', 'since': 'c0', 'to': head,
                                        'rows': [('F-1', 'FALSE-POSITIVE', 'dismissed')]})
                            intact = self.fixture.evaluate(anc, 'c0', head, evs, ['p/5'])
                            if not intact:
                                continue
                            fresh = evs[:-1] + [dict(evs[-1], session='S9')]
                            for lose_spec in lose_specs:
                                how = modes[family_checks % 3]
                                lose = [(n, how) for n in lose_spec]
                                after = self.fixture.evaluate(anc, 'c0', head, evs, ['p/5'], lose=lose)
                                family_checks += 1
                                if not after:
                                    violations.append(('p2_23', dag_name, b_init, t_init, mid_kind, opener_mode,
                                                       lose_spec, how, intact))
                                if self.fixture.evaluate(anc, 'c0', head, fresh, ['p/5'], lose=lose):
                                    fresh_false_refusals.append(('p2_23', dag_name, lose_spec, how))

        # Part B: Exact brute-force world-oracle differential fuzz over 10 DAG topologies (including double_drop,
        # incomplete full reads, plan/replace, and legacy plans). Bias final sessions to reuse earlier review sessions
        # and include clean (non-settling) final reviews to exercise `still_open` fail-opens while skipping trivial
        # fresh-session settling tails. Whenever `chain_problems` accepts under paired loss (and `F-1` remains known to
        # the gate), exhaustively verify every valid representative assignment to the lost reports also accepts intact.
        rev_reps = (
            None,
            ('UNVERIFIED', 'comment'),
            ('CONFIRMED', 'comment'),
            ('FALSE-POSITIVE', 'dismissed'),
            ('CONFIRMED', 'fixed'),
            ('CONFIRMED', 'dismissed'),
            ('UNVERIFIED', 'follow-up'),
            ('CONFIRMED', 'follow-up'),
        )
        repro_reps = ('CONFIRMED', 'FALSE-POSITIVE', 'UNVERIFIED')
        final_oris = (('CONFIRMED', 'fixed'), ('FALSE-POSITIVE', 'dismissed'), None, None)
        oracle_dags = (
            ('linear3', linear3, 'c3', ('c1', 'c2', 'c3')),
            ('linear4', linear4, 'c4', ('c1', 'c2', 'c3', 'c4')),
            ('diamond3', diamond3, 'c3', ('c1', 'c2', 'c3')),
            ('diamond4', diamond4, 'c4', ('c1', 'c2', 'c3', 'c4')),
            ('fork', fork, 'c4', ('c1', 'c2', 'c3', 'c4')),
            ('drop0', drop0, 'c2', ('cd', 'c1', 'c2')),
            ('drop1', drop1, 'c2', ('cd', 'c1', 'c2')),
            ('drop2', drop2, 'c3', ('cd', 'c1', 'c2', 'c3')),
            ('diamond_drop', diamond_drop, 'c3', ('cd', 'c1', 'c2', 'c3')),
            ('double_drop', double_drop, 'c2', ('cd1', 'cd2', 'c1', 'c2')),
        )
        rng = random.Random(20270116)
        oracle_cases = 0
        oracle_worlds = 0
        still_open_worlds = 0
        for case_idx in range(600):
            dag_name, anc, head, commits = oracle_dags[case_idx % len(oracle_dags)]
            use_legacy = (case_idx % 10 == 0)
            planned_legacy = ('F-1',) if use_legacy else ()
            evs = []
            n_ev = rng.randint(4, 6)
            for idx in range(1, n_ev):
                kind = rng.choice(('review', 'review', 'reproduce', 'reproduce', 'plan'))
                if kind == 'plan' and not use_legacy:
                    evs.append({'kind': 'plan', 'findings': ['F-1'] if rng.random() < 0.7 else [],
                                'replace': rng.random() < 0.3})
                elif kind == 'reproduce':
                    evs.append({'kind': 'reproduce', 'name': f'p/{idx}', 'to': rng.choice(commits),
                                'verdicts': [('F-1', rng.choice(repro_reps))]})
                else:
                    ori = rng.choice(rev_reps)
                    evs.append({
                        'kind': 'review', 'name': f'p/{idx}', 'session': rng.choice(('S1', 'S2', 'S3')),
                        'since': rng.choice(('c0', 'c0', commits[0])), 'to': rng.choice(commits),
                        'angle': rng.choice(('all', 'all', 'Security')),
                        'status': rng.choice((None, None, None, 'incomplete')),
                        'rows': [('F-1', *ori)] if ori else [],
                    })
            earlier_sessions = sorted({ev['session'] for ev in evs if ev['kind'] == 'review'})
            final_ori = rng.choice(final_oris)
            final_settling = is_settling(final_ori)
            if earlier_sessions and (final_settling or rng.random() < 0.7):
                final_session = rng.choice(earlier_sessions)
            else:
                final_session = rng.choice(('S1', 'S2', 'S3'))
            final_name = f'p/{n_ev}'
            evs.append({
                'kind': 'review', 'name': final_name, 'session': final_session,
                'since': 'c0', 'to': head, 'angle': 'all',
                'rows': [('F-1', *final_ori)] if final_ori else [],
            })
            report_idxs = [i for i, ev in enumerate(evs[:-1]) if ev['kind'] in ('review', 'reproduce')]
            if len(report_idxs) < 2:
                continue
            lost_idxs = sorted(rng.sample(report_idxs, 2))
            lost_names = tuple(evs[i]['name'] for i in lost_idxs)
            how = modes[case_idx % len(modes)]
            res_lost = self.fixture.evaluate(anc, 'c0', head, evs, [final_name],
                                             planned_legacy=planned_legacy,
                                             lose=[(n, how) for n in lost_names])
            oracle_cases += 1
            if res_lost:
                continue
            # A settling full read at head from a session absent from earlier reviews accepts every world trivially.
            if final_settling and final_session not in earlier_sessions:
                continue
            # Skip cases where no surviving report, reproduce, or final plan mentions F-1 (only lost review knew).
            planned_final = set(planned_legacy)
            for ev in evs:
                if ev['kind'] == 'plan':
                    planned_final = (set(ev.get('findings', ())) if ev.get('replace')
                                     else planned_final | set(ev.get('findings', ())))
            f1_known = (
                'F-1' in planned_final
                or any(ev['kind'] == 'reproduce' for ev in evs)
                or any(ev['kind'] == 'review' and ev['name'] not in lost_names and ev.get('rows') for ev in evs)
            )
            if not f1_known:
                continue
            domains = [repro_reps if evs[i]['kind'] == 'reproduce' else rev_reps for i in lost_idxs]
            for vals in product(*domains):
                w_events = [dict(ev) for ev in evs]
                for i, val in zip(lost_idxs, vals):
                    if w_events[i]['kind'] == 'reproduce':
                        w_events[i]['verdicts'] = [('F-1', val)]
                    else:
                        w_events[i]['rows'] = [('F-1', *val)] if val else []
                oracle_worlds += 1
                if not final_settling:
                    still_open_worlds += 1
                w_res = self.fixture.evaluate(anc, 'c0', head, w_events, [final_name], planned_legacy=planned_legacy)
                if w_res:
                    violations.append(('oracle', case_idx, dag_name, planned_legacy, lost_names, how, vals, w_res))
                    break

        self.assertEqual(fresh_false_refusals[:3], [], f'Fresh-session false refusals: {fresh_false_refusals[:3]}')
        self.assertEqual(violations[:3], [], f'{len(violations)} cross-commit fuzz violations: {violations[:3]}')
        self.assertGreaterEqual(family_checks, 350)
        self.assertGreaterEqual(oracle_cases, 500)
        self.assertGreaterEqual(oracle_worlds, 1200)
        self.assertGreaterEqual(still_open_worlds, 200)


if __name__ == '__main__':
    unittest.main()

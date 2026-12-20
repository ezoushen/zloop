"""Resolve frozen obligations from original observations before projecting either view."""
import hashlib
import json
from pathlib import Path
import re
import shlex

from jsonschema import Draft202012Validator, FormatChecker

import check_receipts
import review_target

SCHEMAS = Path(__file__).resolve().parents[1] / 'schemas'
PASS, MAYBE, FAIL = 'VERIFIED', 'INCONCLUSIVE', 'NOT VERIFIED'
KEY = ('ticket', 'criteria', 'criterion')


def canonical(value):
    # The projection has fixed ASCII keys and integral numbers only.
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':')).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(value):
    return sha(canonical(value))


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('duplicate key')
    return result


def read(data):
    return json.loads(data.decode(), object_pairs_hook=unique)


def validate(name, value):
    schema = read((SCHEMAS / f'{name}.schema.json').read_bytes())
    if not Draft202012Validator(schema, format_checker=FormatChecker()).is_valid(value):
        raise ValueError(f'invalid {name}')


def retained(root, relative):
    path = root / relative
    if (Path(relative).is_absolute() or '..' in Path(relative).parts or not path.is_file()
            or path.resolve() != root.resolve() / relative):
        raise ValueError('missing or unsafe retained file')
    return path.read_bytes()


def criteria(path, ticket):
    accepted = check_receipts.criteria(path)
    section = check_receipts.acceptance_section(path.read_text())
    if not section or accepted['problems'] or sha(section.encode()) != accepted['criteria']:
        raise ValueError('unusable acceptance section')
    rows = []
    for n, item in enumerate(check_receipts.acceptance_items(section), 1):
        [(actor, verify)] = re.findall(r'^\s*Verify \((code|user|agent)\):[ \t]*(.+)$', item, re.M)
        row = dict(ticket=ticket, criteria=accepted['criteria'], criterion=n,
                   wording=item.splitlines()[0].strip(), verify=verify.strip())
        if actor == 'code':
            row['claim'] = re.search(r'^\s*Test claim:[ \t]*(.+)$', item, re.M)[1].strip()
        rows.append(row)
    return rows


def inventory(root, scope):
    seen = set()
    for source in scope['sources']:
        ticket = source['ticket']
        if source['kind'] not in ('managed', 'inline', 'remote', 'manual', 'standalone',
                                  'project', 'effort', 'review', 'e2e', 'hosted'):
            raise ValueError('unknown source kind')
        if ticket in seen:
            raise ValueError('duplicate ticket')
        seen.add(ticket)
        retained(root, source['path'])
        rows = criteria(root / source['path'], ticket)
        if not rows or rows[0]['criteria'] != source['criteria']:
            raise ValueError('acceptance changed')
        for row, rule in zip(rows, source['rules'], strict=True):
            if row.keys() & rule.keys() or rule.keys() - {
                    'required', 'phase', 'authority', 'rule', 'expected', 'comparison',
                    'levels', 'decision_ids', 'assignment', 'command', 'visual'}:
                raise ValueError('invalid frozen rule')
            if 'execution' in rule['levels'] and not rule.get('command'):
                raise ValueError('missing original command')
            if 'claim' in row and ('execution' not in rule['levels'] or rule['authority'] != 'receipt'):
                raise ValueError('code criterion requires test receipts')
            if source['kind'] in ('review', 'e2e') and rule['phase'] != 'publication':
                raise ValueError('integrated judgment required before publication')
            yield dict(row, **rule)


def receipt(root, row, item, attempt, files):
    log = files['log']
    command = item['rerun']['command']
    if command != row['command'] or item['rerun']['exit_code'] != 0:
        raise ValueError('different command or failed execution')
    if 'gate' in item and 'claim' not in row:
        bound = review_target.integrated_binding(root.parent.parent, root.name, attempt, log)
        if bound['command'] != command or bound['run_id'] != item['gate']['run_id']:
            raise ValueError('different gate')
    else:
        saved = read(files['source'].read_bytes())
        summary = read(files['receipt'].read_bytes())
        proof = summary['tdd']
        assigned = saved['check_receipts']
        if (not check_receipts.retained_receipt(files['receipt'], sha(files['receipt'].read_bytes()),
                                               saved, saved['result']['checks_collected_ns'])
                or not assigned or row['claim'] not in assigned['claims'] or assigned['criteria'] != row['criteria']
                or item['tdd']['claim'] != row['claim'] or saved['attempt'] != attempt['attempt']
                or proof['claim'] != row['claim'] or proof['phase'] != 'green'
                or proof['source']['head'] != attempt['head'] or summary['log'] != str(log)
                or proof['command_sha256'] != sha(json.dumps(command).encode())
                or saved['result']['check_receipts'].get(str(files['receipt'])) != sha(files['receipt'].read_bytes())
                or check_receipts.problems(saved, attempt['head'], base=attempt['base'])):
            raise ValueError('unbound test')
    return 'passed'


def observe(root, row, item, attempt, files, judgment):
    if row['authority'] == 'observer':
        if item['rerun'].get('observer', row['rule']) != row['rule']:
            raise ValueError('different observer')
        return judgment and judgment['result']
    if row['authority'] == 'receipt':
        return receipt(root, row, item, attempt, files)
    if row['rule'] == 'exact-text' and not row['comparison']:
        [path] = files.values()
        return path.read_text().strip()
    if row['rule'] == 'equal-bytes' and row['comparison']:
        return 'equal' if files['baseline'].read_bytes() == files['candidate'].read_bytes() else 'different'
    raise ValueError('unknown extraction')


def load_attempt(root, pin):
    folder = Path('reports/evidence')
    for key in ('assignment', 'attempt', 'head'):
        if not re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]*', pin[key]):
            raise ValueError('invalid attempt identity')
        folder /= pin[key]
    data = retained(root, folder / 'evidence.json')
    attempt = read(data)
    validate('evidence', attempt)
    if sha(data) != pin['sha256'] or any(attempt[k] != pin[k] for k in ('assignment', 'attempt', 'head')):
        raise ValueError('attempt changed')
    return folder, attempt


def resolve(root, scope, state, head):
    if scope['schema'] != 1 or state['schema'] != 1:
        raise ValueError('unsupported version')
    rows = list(inventory(root, scope))
    state = dict(state, **{k: sorted(state[k], key=canonical) for k in ('attempts', 'ready', 'judgments')})
    scope = dict(scope, sources=sorted(scope['sources'], key=canonical))
    for row in rows:
        for k in ('levels', 'decision_ids'):
            row[k] = sorted(row[k], key=canonical)
    gaps, claims, evidence, attempts = [], [], [], {}
    broken = set()
    ids = set()
    for pin in sorted(state['attempts'], key=canonical):
        identity = pin['assignment'], pin['attempt']
        if identity in attempts:
            raise ValueError('duplicate attempt')
        try:
            folder, attempt = load_attempt(root, pin)
        except (OSError, ValueError):
            broken.add(pin['assignment'])
            continue
        attempts[identity] = pin, folder, attempt
        for item in attempt['items']:
            if item['evidence_id'] in ids:
                raise ValueError('duplicate evidence')
            ids.add(item['evidence_id'])

    for row in sorted(rows, key=lambda r: tuple(r[k] for k in KEY)):
        key = {k: row[k] for k in KEY}
        assignment = row['assignment']
        claim = dict(row, gap_ids=[], verdict=PASS, evidence_ids=[], observed=None)
        for field in ('assignment', 'command', 'visual'):
            claim.pop(field, None)
        claims.append(claim)

        def gap(reason, verdict=FAIL):
            gid = f'G{len(gaps)+1}'
            gaps.append(dict(id=gid, scope=[row['ticket']], reason=reason,
                             next_probe='Recheck criterion ' + str(row['criterion']) + ' and retain proof'))
            claim['gap_ids'].append(gid)
            if claim['verdict'] != FAIL:
                claim['verdict'] = verdict

        if assignment in broken:
            gap('Missing or changed attempt')
        if set(row['decision_ids']) - set(state['ready']):
            gap('Decision unavailable')
        matches, retired = {}, {}
        for pin, folder, attempt in attempts.values():
            if pin['assignment'] != assignment:
                continue
            for item in sorted(attempt['items'], key=canonical):
                if key not in item['covers']:
                    continue
                eid = item['evidence_id']
                files, exports = {}, []
                for artifact in sorted(item['artifacts'], key=canonical):
                    role = artifact['role']
                    try:
                        path = folder / artifact['path']
                        data = retained(root, path)
                        if role in files or sha(data) != artifact['sha256']:
                            raise ValueError('changed or ambiguous')
                    except (OSError, ValueError):
                        gap('Missing or changed ' + role)
                        continue
                    files[role] = root / path
                    exports.append(dict(original_sha256=sha(data), export_sha256=sha(data),
                                        approval='private', media_type='text/plain'))
                missing = {'baseline', 'candidate'} - files.keys() if row['comparison'] else set()
                for side in sorted(missing):
                    gap('Missing comparison ' + side)
                if missing or len(exports) != len(item['artifacts']):
                    continue
                digests = sorted({a['original_sha256'] for a in exports})
                judgments = [j for j in state['judgments'] if j['key'] == key and j['evidence_id'] == eid]
                if len(judgments) > 1:
                    raise ValueError('ambiguous judgment')
                judge = judgments[0] if judgments else None
                disposition = judge['disposition'] if judge else 'current'
                run = item['rerun']
                proof = dict(evidence_id=eid, assignment=assignment, attempt=pin['attempt'],
                             base=attempt['base'], head=pin['head'], environment=attempt['environment'],
                             level=item['level'], observed=item['observed'], source=item['source'],
                             exports=exports, rerun=run['steps'] if 'steps' in run else [shlex.join(run['command'])],
                             disposition=disposition)
                if not any(p['evidence_id'] == eid for p in evidence):
                    evidence.append(proof)
                claim['evidence_ids'].append(eid)
                if judge and (judge['pin'] != pin or judge['digests'] != digests or judge['actor'] != row['rule']):
                    gap('Unbound judgment')
                    continue
                if item['level'] == 'execution' and (run['exit_code'] != 0 or
                        row.get('command') != run['command']):
                    gap('Execution failed or command changed')
                    continue
                if attempt['base'] != scope['base'] or pin['head'] != head:
                    if (not judge or not judge.get('equivalence', '').strip() or judge.get('target') != head
                            or row['authority'] == 'receipt' or attempt['base'] != scope['base']):
                        gap('Stale revision')
                        continue
                    claim['equivalence'] = judge['equivalence']
                try:
                    signal = observe(root, row, item, attempt, files, judge)
                except (KeyError, TypeError, OSError, ValueError):
                    gap('Invalid receipt, extraction or comparison')
                    continue
                if signal is None or disposition == 'ambiguous':
                    gap('Awaiting judgment or unambiguous activity', MAYBE)
                    continue
                if signal != item['observed'] or (judge and judge['result'] != signal):
                    gap('Observation mismatch')
                    continue
                if disposition == 'invalidated' and judge.get('cause', '').strip():
                    retired[eid] = judge.get('replacement')
                    continue
                if signal != row['expected'] or disposition not in ('confirmed', 'current'):
                    gap('Contrary result')
                    continue
                matches[eid] = item['level']
                claim.update(observed=signal, adjudication=dict(reference=digest(judge or [key, pin, row['rule'], signal]),
                             actor=row['rule'], head=pin['head'], artifact_digests=digests, disposition=disposition))
        if any(replacement not in matches for replacement in retired.values()):
            gap('Missing replacement')
        if not claim['evidence_ids']:
            gap('Pending completion check' if row['phase'] == 'completion' else 'No retained observation')
        elif claim['verdict'] == PASS and set(row['levels']) - set(matches.values()):
            gap('Missing evidence kind')

    required = [c['verdict'] for c in claims if c['required'] and
                (state['phase'] == 'completion' or c['phase'] == 'publication')]
    verdict = FAIL if not required or FAIL in required else MAYBE if MAYBE in required else PASS
    for field in ('review_head', 'e2e_head'):
        if state[field] != head:
            gaps.append(dict(id=f'G{len(gaps)+1}', scope=[scope['slug']], reason='Missing current '+field,
                             next_probe='Refresh the integrated binding'))
            verdict = FAIL
    report = dict(schema=1, slug=scope['slug'], base=scope['base'], head=head, phase=state['phase'],
                  review_head=state['review_head'], e2e_head=state['e2e_head'], research_sha256=state['research_sha256'],
                  input_sha256=digest([1, scope, state, head]), claims=claims, gaps=gaps, evidence=evidence, verdict=verdict)
    validate('verification-report', report)
    return report

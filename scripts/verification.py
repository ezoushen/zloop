"""Resolve frozen obligations from original observations before projecting either view."""
import argparse
import urllib.request
import urllib.parse
import http.client
import base64
import hashlib
from html import escape
import io
import os
import sys
import tempfile
from contextlib import closing
import sqlite3
import stat
import json
from pathlib import Path
import re
import shlex
import subprocess

if __name__ == '__main__':
    sys.dont_write_bytecode = True

from jsonschema import Draft202012Validator, FormatChecker

from PIL import Image

import check_receipts
import review_target
import next_tickets
import run_control
import worker_lifecycle
import front_matter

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


def remote_criteria(sources):
    """Only native tickets require a single source. Workstream checks can share a slug."""
    remote = {}
    for source in sources:
        if source['kind'] == 'remote':
            ticket = source['ticket']
            if ticket in remote:
                return None
            remote[ticket] = source['criteria']
    return remote


def inventory(root, scope):
    seen = set()
    for source in scope['sources']:
        ticket = source['ticket']
        if source['kind'] not in ('managed', 'inline', 'remote', 'manual', 'standalone',
                                  'project', 'effort', 'review', 'e2e', 'hosted'):
            raise ValueError('unknown source kind')
        identity = ticket, source['criteria']
        if identity in seen:
            raise ValueError('duplicate ticket')
        seen.add(identity)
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
            if source['kind'] in ('managed', 'inline', 'remote', 'manual') or source['path'].startswith('issues/'):
                rule = dict(rule, required=True, phase='publication')
            yield dict(row, kind=source['kind'], path=source['path'], **rule)


def receipt(root, row, item, attempt, files, *, retired=False):
    log = files['log']
    command = item['rerun']['command']
    if command != row['command'] or item['rerun']['exit_code'] != 0:
        raise ValueError('different command or failed execution')
    if row['kind'] == 'inline':
        if (row['rule'] not in ('marker','unittest') or not all(
                check_receipts.observed_claim(files[role], phase, row['claim'], row['rule'])
                for role, phase in [('source','red'), ('log','green')])):
            raise ValueError('unproven inline test')
        return 'passed'
    if 'gate' in item and 'claim' not in row:
        if retired:
            main, head = root.parent.parent, attempt['head']
            if review_target.run(main, 'git', 'rev-parse', '--verify', '--end-of-options', f'{head}^{{commit}}') != head:
                raise ValueError('unknown historical commit')
            bound = review_target.gate_at_commit(main, head, log)
        else:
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
                or saved['dispatch_assignment']['assignment'] != row['assignment']
                or attempt['assignment'] != row['assignment']
                or check_receipts.problems(saved, attempt['head'], ticket=root/row['path'], base=attempt['base'])):
            raise ValueError('unbound test')
    return 'passed'


def observe(root, row, item, attempt, files, judgment):
    if row['authority'] == 'observer':
        if item['rerun'].get('observer', row['rule']) != row['rule']:
            raise ValueError('different observer')
        return judgment and judgment['result']
    if row['authority'] == 'receipt':
        return receipt(root, row, item, attempt, files,
                       retired=judgment and judgment['disposition'] == 'invalidated')
    if row['rule'] == 'exact-text' and not row['comparison']:
        [path] = files.values()
        return path.read_text().strip()
    if row['rule'] == 'equal-bytes' and row['comparison']:
        return 'equal' if files['baseline'].read_bytes() == files['candidate'].read_bytes() else 'different'
    raise ValueError('unknown extraction')


def attempt_folder(pin):
    folder = Path('reports/evidence')
    for key in ('assignment', 'attempt', 'head'):
        if not all(re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]*', part) for part in pin[key].split('/')):
            raise ValueError('invalid attempt identity')
        folder /= pin[key].replace('/', '%2F')
    return folder


def load_attempt(root, pin):
    folder = attempt_folder(pin)
    data = retained(root, folder / 'evidence.json')
    attempt = read(data)
    validate('evidence', attempt)
    if sha(data) != pin['sha256'] or any(attempt[k] != pin[k] for k in ('assignment', 'attempt', 'head')):
        raise ValueError('attempt changed')
    return folder, attempt


def read_workers(db):
    # Immutable reads never open sidecars, but cannot see commits held only in a WAL.
    db = db.parent.resolve() / db.name

    def generation():
        info = db.lstat()
        if not stat.S_ISREG(info.st_mode):
            return None
        for suffix in ('-wal', '-journal'):
            try:
                if db.with_name(db.name + suffix).stat().st_size:
                    return None
            except FileNotFoundError:
                pass
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    before = generation()
    if before is None:
        return None
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro&immutable=1', uri=True)) as connection:
        workers = worker_lifecycle.attempts(connection)
    return workers if before == generation() else None


def authority(root, scope, state, head, attempts, rows):
    """Reconcile the proposed snapshot with records outside the report inputs."""
    problems = []
    if remote_criteria(scope['sources']) is None:
        problems.append('Conflicting remote ticket criteria')
    expected = {folder/'evidence.json' for _, folder, _ in attempts.values()}
    actual = {p.relative_to(root) for p in (root/'reports/evidence').rglob('evidence.json')}
    for path in actual - expected:
        record = read(retained(root, path))
        if any('ticket' in key for item in record['items'] for key in item['covers']):
            problems.append('Unlisted retained attempt')
    joins = {(canonical(key), item['evidence_id'], canonical(pin))
             for pin, _, attempt in attempts.values() for item in attempt['items'] for key in item['covers']}
    if any((canonical(j['key']), j['evidence_id'], canonical(j['pin'])) not in joins for j in state['judgments']):
        problems.append('Orphan judgment')
    tickets = {p.relative_to(root).as_posix() for p in (root/'issues').glob('*.md')}
    if tickets != {r['path'] for r in rows if r['path'].startswith('issues/')}:
        problems.append('Board differs from inventory')
    if any(r['kind'] == 'standalone' for r in rows) and any(r['kind'] != 'standalone' for r in rows):
        problems.append('Mixed standalone scope')
    if all(r['kind'] == 'standalone' for r in rows) and not (root.parent.name == '.scratch' and
            (tickets or (root/'reports/review.json').exists() or (root/'reports/workers.sqlite').exists())):
        return problems, None
    if root.name != scope['slug'] or root.parent.name != '.scratch':
        return problems + ['Missing workstream binding'], None
    try:
        frozen = read(retained(root, 'verification-freeze.json'))
        if frozen != scope:
            problems.append('Changed frozen inventory')
        for source in scope['sources']:
            if source['path'] in tickets:
                fields = front_matter.parse(retained(root, source['path']).decode())
                if not fields or fields.get('ticket') != source['ticket']:
                    problems.append('Wrong board identity')
        db = root/'reports/workers.sqlite'
        workers = read_workers(db)
        if workers is None:
            return problems + ['Worker database is not a regular file, changed or has a pending journal'], None
        collected = {w['attempt']: w for w in workers if w.get('result')}
        for name, worker in collected.items():
            if worker.get('job') == 'ticket':
                assignment = worker['dispatch_assignment']['assignment']
                if (assignment, name) not in attempts:
                    problems.append('Unlisted collected attempt')
        fm = run_control.review_fields(root) or {}
        binding = read(retained(root, 'reports/review.json'))
        gate = binding['integrated']
        log = Path(gate['receipt'].removesuffix('.summary.json'))
        repo = root.parent.parent
        if fm.get('workstream_branch') == 'main':
            if subprocess.run(['git','-C',str(repo),'merge-base','--is-ancestor',head,'refs/heads/main'],
                              capture_output=True).returncode:
                raise ValueError('Reviewed commit is outside main')
            current = dict(branch='main', **review_target.gate_at_commit(repo,head,log))
        else:
            current = review_target.integrated_binding(repo,root.name,dict(head=head),log)
        if (binding['resolution']['head'] != head or gate != current
                or Path(binding['report']) != root/'reports/spec-review.md'
                or fm.get('review_diff_base') != scope['base']):
            problems.append('Conflicting integrated binding')
        for field, job in [('review_by','diff-review'), ('e2e_by','e2e-gate')]:
            names = fm[field] if isinstance(fm[field], list) else [fm[field]]
            if not names or any(fm.get(k) != (value or (scope['base'] if k == 'review_diff_base' else head))
                                for k,value in next_tickets.VERDICTS[field].items()):
                problems.append('Missing current '+field)
            for name in names:
                worker = collected[name]
                if (worker['job'] != job or worker['result']['status'] != 'completed'
                        or worker['result']['head'] != head
                        or next_tickets.returned_verdict_problems(field, name, worker, fm)):
                    problems.append('Invalid collected '+field)
        return problems, digest([fm, binding])
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        return problems + ['Missing independent review or E2E binding'], None


def resolve(root, scope, state, head):
    if scope['schema'] != 1 or state['schema'] != 1:
        raise ValueError('unsupported version')
    rows = read(canonical(list(inventory(root, scope))))
    state = dict(state, **{k: sorted(state[k], key=canonical) for k in ('attempts', 'ready', 'judgments')})
    scope = read(canonical(scope))
    for source in scope['sources']:
        for rule in source['rules']:
            for field in ('levels', 'decision_ids'):
                rule[field].sort(key=canonical)
    scope['sources'].sort(key=canonical)
    for row in rows:
        row['levels'].sort()
        row['decision_ids'].sort()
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
        for field in ('assignment', 'command', 'visual', 'kind', 'path'):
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
        matches, retired, present = {}, {}, set()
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
                exports = list({a['original_sha256']: a for a in exports}.values())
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
                if item['level'] == 'execution' and (row.get('command') != run['command'] or
                        (disposition != 'invalidated' and run['exit_code'] != 0)):
                    gap('Execution failed or command changed')
                    continue
                try:
                    signal = observe(root, row, item, attempt, files, judge)
                except (KeyError, TypeError, OSError, ValueError):
                    gap('Invalid receipt, extraction or comparison')
                    continue
                if disposition == 'invalidated':
                    if (attempt['base'] != scope['base'] or not judge.get('cause', '').strip()
                            or signal != item['observed'] or judge['result'] != signal):
                        gap('Invalid retirement')
                    else:
                        retired[eid] = (judge.get('replacement'), item['level'])
                    continue
                if attempt['base'] != scope['base'] or pin['head'] != head:
                    if (row['kind'] in ('review', 'e2e') or not judge or not judge.get('equivalence', '').strip() or judge.get('target') != head
                            or row['authority'] == 'receipt' or attempt['base'] != scope['base']):
                        gap('Stale revision')
                        continue
                    claim['equivalence'] = judge['equivalence']
                present.add(item['level'])
                if signal is None or disposition == 'ambiguous':
                    gap('Awaiting judgment or unambiguous activity', MAYBE)
                    continue
                if signal != item['observed'] or (judge and judge['result'] != signal):
                    gap('Observation mismatch')
                    continue
                if signal != row['expected'] or disposition not in ('confirmed', 'current'):
                    gap('Contrary result')
                    continue
                if pin['head'] == head:
                    matches[eid] = item['level']
                claim.update(observed=signal, adjudication=dict(reference=digest(judge or [key, pin, row['rule'], signal]),
                             actor=row['rule'], head=pin['head'], artifact_digests=digests, disposition=disposition))
        if any(matches.get(replacement) != level for replacement, level in retired.values()):
            gap('Missing replacement')
        if not claim['evidence_ids']:
            gap('Pending completion check' if row['phase'] == 'completion' else 'No retained observation')
        for level in sorted(set(row['levels']) - present):
            gap('Missing ' + level)

    required = [c['verdict'] for c in claims if c['required'] and
                (state['phase'] == 'completion' or c['phase'] == 'publication')]
    verdict = FAIL if not required or FAIL in required else MAYBE if MAYBE in required else PASS
    problems, binding = authority(root, scope, state, head, attempts, rows)
    for reason in sorted(set(problems)):
        gaps.append(dict(id=f'G{len(gaps)+1}', scope=[scope['slug']], reason=reason,
                         next_probe='Reconcile frozen scope, attempts and review records'))
        verdict = FAIL
    for field in ('review_head', 'e2e_head'):
        if binding is not None and state[field] != head:
            gaps.append(dict(id=f'G{len(gaps)+1}', scope=[scope['slug']], reason='Missing current '+field,
                             next_probe='Refresh the integrated binding'))
            verdict = FAIL
    report = dict(schema=1, slug=scope['slug'], base=scope['base'], head=head, phase=state['phase'],
                  review_head=state['review_head'] if binding else None, e2e_head=state['e2e_head'] if binding else None, research_sha256=state['research_sha256'],
                  input_sha256=digest([1, scope, state, head, binding]), claims=claims, gaps=gaps, evidence=evidence, verdict=verdict)
    evidence.sort(key=lambda p: (p['assignment'], p['attempt'], p['evidence_id']))
    for proof in evidence:
        for k in ('tools', 'input_digests'):
            proof['environment'][k].sort(key=canonical)
        proof['exports'].sort(key=lambda a: (a['original_sha256'], a['export_sha256'], canonical(a)))
    gaps.sort(key=lambda g: g['id'])
    validate('verification-report', report)
    return report


def safe_text(value):
    # Permit labels and inert prose, including escaped tag examples, never shell syntax or locations.
    plain = re.sub(r'</[a-zA-Z]+>', '', value)
    if (not re.fullmatch(r'[\w .,!?()<>\n-]*', plain)
            or re.search(r'(?i)(?:^|[\s(])-\w|--|\b(?:bearer|secret|token|password)\b|sk-', plain)):
        raise ValueError('private content')
    return value


def approve(root, report, scope, state):
    policy = read(retained(root, 'reports/approval.json'))
    if (policy['version'] != 1 or policy['audience'] != 'owner' or not policy['reviewer'].strip()
            or policy['snapshot'] != digest(report) or sorted(policy['fields']) != sorted(report)):
        raise ValueError('unapproved snapshot')
    policy['fields'].sort()
    cards = {}
    roles, steps = {}, {}
    for pin in state['attempts']:
        _, attempt = load_attempt(root, pin)
        for item in attempt['items']:
            roles[item['evidence_id']] = sorted(item['artifacts'], key=lambda a: (a['sha256'], canonical(a)))
            if 'steps' in item['rerun']:
                steps[item['evidence_id']] = item['rerun']['steps']
    def project(proof):
        eid = proof['evidence_id']
        # Execution arguments are private. Only the separately reviewed instructions leave retention.
        proof['rerun'] = policy['rerun'][eid]
        if eid in steps and proof['rerun'] != steps[eid]:
            raise ValueError('changed manual steps')
        cards[eid] = []
        by_digest = {x['original_sha256']: x for x in proof['exports']}
        for artifact in roles[eid]:
            original = artifact['sha256']
            export = by_digest[original]
            spec = policy['exports'][original]
            data = retained(root, Path('reports/exports') / spec['sha256'])
            if sha(data) != spec['sha256'] or not data or spec['adequate'] is not True:
                raise ValueError('invalid export')
            if spec['media_type'] == 'image/png' and spec.get('pixels_reviewed') is True:
                with Image.open(io.BytesIO(data), formats=['PNG']) as image:
                    clean = image.convert('RGBA')
                    clean.info.clear()
                    output = io.BytesIO()
                    clean.save(output, format='PNG')
                    data = output.getvalue()
                if sha(data) != spec['sha256']:
                    raise ValueError('approve the metadata-free image')
                content = '<img alt="Reviewed proof" src="data:image/png;base64,' + base64.b64encode(data).decode() + '">'
            elif spec['media_type'] == 'text/plain' and data.strip():
                content = '<pre>' + escape(safe_text(data.decode())) + '</pre>'
            else:
                raise ValueError('unsupported export')
            export.update(export_sha256=sha(data), media_type=spec['media_type'], approval=digest(policy))
            cards[eid].append((artifact['role'], original, content))
    unavailable = set()
    for proof in report['evidence']:
        try:
            project(proof)
        except (ValueError, KeyError, OSError, TypeError):
            unavailable.add(proof['evidence_id'])
    report['evidence'] = [p for p in report['evidence'] if p['evidence_id'] not in unavailable]
    for row, claim in zip(sorted(inventory(root, scope), key=lambda r: tuple(r[k] for k in KEY)),
                          report['claims'], strict=True):
        ids = claim['evidence_ids']
        missing = bool(unavailable.intersection(ids))
        if row.get('visual') and claim['verdict'] == PASS:
            needed = {'baseline','candidate'} if row['comparison'] else {'observation'}
            for eid in ids:
                images = {role for role, _, content in cards.get(eid, []) if content.startswith('<img ')}
                missing |= not needed <= images
        if missing:
            claim['evidence_ids'] = [eid for eid in ids if eid not in unavailable]
            claim.pop('adjudication', None)
            claim.update(verdict=FAIL, observed=None)
            gid = 'X'+str(len(report['gaps'])+1)
            claim['gap_ids'].append(gid)
            report['gaps'].append(dict(id=gid, scope=[claim['ticket']], reason='Export unavailable',
                                       next_probe='Review each required artifact and comparison side'))
            if claim['required'] and (claim['phase']=='publication' or report['phase']=='completion'):
                report['verdict'] = FAIL
    report['gaps'].sort(key=lambda g:g['id'])

    identities = {scope['slug'], *(source['ticket'] for source in scope['sources'])}

    def scope_id(value):
        if value not in identities:
            raise ValueError('unknown scope')
        if not re.fullmatch(r'[\w-][\w.-]*/[0-9]+', value):
            safe_text(value)

    def scan(value):
        if isinstance(value, dict):
            for name, field in value.items():
                if name == 'media_type' and field in ('text/plain', 'image/png'):
                    continue
                if name == 'scope':
                    for identity in field:
                        scope_id(identity)
                    continue
                if name == 'ticket':
                    scope_id(field)
                    continue
                if name in ('assignment','attempt') and re.fullmatch(r'[\w.-]+(?:/[\w.-]+)*',field):
                    continue
                scan(field)
        elif isinstance(value, list):
            for entry in value:
                scan(entry)
        elif isinstance(value, str):
            safe_text(value)
    scan(report)
    report['input_sha256'] = digest([2, report['input_sha256'], policy])
    return cards


def withheld(report):
    # Reasons and probes are fixed resolver messages. Never copy a private scope or free-text field.
    gaps = {g['id']: dict(id=g['id'], scope=['workstream'], reason=g['reason'],
                          next_probe=g['next_probe']) for g in report['gaps']}
    claims = []
    for n, c in enumerate(report['claims'], 1):
        opaque = 'T'+digest([c[k] for k in KEY])[:16]
        for gid in c['gap_ids']:
            gaps[gid]['scope'] = [opaque]
        gid = f'X{n}'
        gaps[gid] = dict(id=gid,scope=[opaque],reason='Export unavailable',
                         next_probe='Review the retained proof and approve a safe export')
        claims.append(dict(ticket=opaque,criteria=digest(opaque),criterion=n,wording='Withheld',
                           verify='Withheld',expected='Withheld',rule='Withheld',observed=None,
                           evidence_ids=[],decision_ids=[],gap_ids=[*c['gap_ids'],gid],verdict=FAIL,
                           required=c['required'],phase=c['phase'],authority='observer',
                           comparison=False,levels=['observation']))
    return dict(schema=1,slug='withheld',base='0'*40,head='0'*40,review_head=None,e2e_head=None,
                phase=report['phase'],input_sha256=digest(report),research_sha256=digest([]),
                claims=claims,gaps=[gaps[k] for k in sorted(gaps)],evidence=[],verdict=FAIL)


STYLE = """body{font:16px/1.5 system-ui;max-width:68rem;margin:auto;padding:1rem;color:#142d39;
overflow-wrap:anywhere}article,section{border-top:2px solid #397470;padding:1em 0}
.pair{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,22rem),1fr));gap:1em}
pre{white-space:pre-wrap}img{max-width:100%}a{color:#00569d}h2{font-size:1.2rem}"""


def html(report, cards):
    out = ['<!doctype html><html lang="en"><meta charset="utf-8">',
           """<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:">""",
           '<meta name="viewport" content="width=device-width,initial-scale=1">',
           '<title>Verification</title><style>'+STYLE+'</style><body>',
           f'<h1>{report["verdict"]}</h1><p>{escape(report["slug"])} · {report["phase"]} · {report["head"]}</p>']
    links = {p['evidence_id']: f'proof{i}' for i, p in enumerate(report['evidence'])}
    gaps = {g['id']: escape(g['reason']+' · '+g['next_probe']) for g in report['gaps']}
    required = {gid for c in report['claims'] if c['required'] for gid in c['gap_ids']}
    out.append('<h2>Required gaps</h2>')
    for gid, text in gaps.items():
        if gid in required or not any(gid in c['gap_ids'] for c in report['claims']):
            out.append(f'<p><a href="#{gid}">{gid}</a> {text}</p>')
    out.append('<h2>Outcomes and evidence</h2>')
    for i, c in enumerate(report['claims']):
        out.append(f'<article id="row{i}"><b>{escape(c["ticket"])} · {c["criterion"]} · {c["verdict"]}</b>'
                   f'<h2>{escape(c["wording"])}</h2><p>Expected {escape(c["expected"])} · '
                   f'Observed {escape(c["observed"] or "pending")}</p>')
        for eid in c['evidence_ids']:
            out.append(f'<a href="#{links[eid]}">{escape(eid)} · proof and rerun</a> ')
        for gid in c['gap_ids']:
            out.append(f'<p id="{gid}"><a href="#{gid}">{gid}</a> {gaps[gid]} · {escape(c["verify"])}</p>')
        out.append('</article>')
    for g in report['gaps']:
        if not any(g['id'] in c['gap_ids'] for c in report['claims']):
            out.append(f'<p id="{g["id"]}">{gaps[g["id"]]}</p>')
    for p in report['evidence']:
        eid = p['evidence_id']
        out.append(f'<section id="{links[eid]}"><h2>{escape(eid)} · {escape(p["disposition"])}</h2>')
        for field in ('source', 'assignment', 'attempt', 'base', 'head', 'observed', 'environment'):
            out.append(f'<p>{field} · {escape(canonical(p[field]).decode())}</p>')
        out.append('<div class="pair">')
        for role, original, content in sorted(cards[eid]):
            out.append(f'<div><b>{role}</b><p>{original}</p>{content}</div>')
        out.append('</div><h3>Rerun</h3><ol>')
        out.extend('<li>'+escape(step)+'</li>' for step in p['rerun'])
        out.append('</ol></section>')
    return ''.join(out).encode() + b'</body></html>'


def build(root, head, expected=None):
    if expected and (root / 'reports/inventory.json').exists():
        raise ValueError('standalone needs a separate output root')
    scope = read(expected.read_bytes() if expected else retained(root, 'reports/inventory.json'))
    state = read(retained(root, 'reports/observations.json'))
    if expected and any(source['kind'] != 'standalone' for source in scope['sources']):
        raise ValueError('expected set must be standalone')
    if expected and (state['research_sha256'] != digest([]) or any(
            row['decision_ids'] for row in inventory(root, scope))):
        raise ValueError('standalone cannot certify decisions')
    report = resolve(root, scope, state, head)
    try:
        public = read(canonical(report))
        cards = approve(root, public, scope, state)
        report = public
    except (ValueError, KeyError, TypeError, OSError):
        report = withheld(report)
        cards = {}
    validate('verification-report', report)
    return canonical(report), html(report, cards)


def run(action, root, head, expected=None):
    pair = build(root, head, expected)
    names = ['verification.json', 'verification.html']
    folder = root / 'reports'
    if action == 'check':
        try:
            current = all(retained(root, 'reports/'+name) == data for name, data in zip(names, pair))
        except (ValueError, OSError):
            current = False
        if not current or read(pair[0])['verdict'] != PASS:
            print('Current report with gaps' if current else 'Output stale or absent. Do not present saved files.',
                  file=sys.stderr)
            for gap in read(pair[0])['gaps']:
                print(gap['id'], gap['reason'], gap['next_probe'], file=sys.stderr)
            return 1
    else:
        with tempfile.TemporaryDirectory(dir=folder) as temp:
            for name, data in zip(names, pair):
                (Path(temp)/name).write_bytes(data)
            if build(root, head, expected) != pair:
                raise ValueError('inputs changed')
            for name in names:
                os.replace(Path(temp)/name, folder/name)
    return 0 if read(pair[0])['verdict'] == PASS else 1


def reviewer_link(page):
    """Probe only the exact HTTPS URL approved by the host for this export."""
    url = os.environ.get('ZLOOP_REVIEWER_URL', '')
    if not url or os.environ.get('ZLOOP_REVIEWER_SHA256') != sha(page):
        return None

    class Direct(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None

    try:
        parts = urllib.parse.urlsplit(url)
        if (parts.scheme != 'https' or not parts.hostname or parts.username is not None
                or parts.query or parts.fragment or not re.fullmatch(r'https://[A-Za-z0-9._:/~-]+', url)):
            return None
        with urllib.request.build_opener(Direct).open(url, timeout=10) as response:
            if response.geturl() == url and response.read(len(page)+1) == page:
                return url
    except (OSError, ValueError, http.client.HTTPException):
        pass
    return None


def delivery(root, head, phase, owner=False):
    """Reconcile both gates without changing the owner's files."""
    result = dict(ok=False, verdict=FAIL, head=head, gaps=[])
    gaps = result['gaps']
    try:
        data, page = build(root, head)
        report = read(data)
        gaps.extend(g['id'] + ' ' + g['reason'] for g in report['gaps'])
        if (report['slug'] != root.name or report['review_head'] != head or report['e2e_head'] != head
                or retained(root,'reports/verification.json') != data
                or retained(root,'reports/verification.html') != page):
            gaps.append('Stale report or integrated binding')
            return result
        if report['verdict'] != PASS or phase == 'completion' and report['phase'] != phase:
            gaps.append('Required proof missing for '+phase)
            return result
        binding = run_control.research(root, phase='pr')
        identity = digest(binding) if binding['external'] else binding['sha256']
        if (report['research_sha256'] != identity or
                any(set(c['decision_ids']) - set(binding['decisions']) for c in report['claims'])):
            gaps.append('Research binding changed')
            return result
        sources = read(retained(root,'verification-freeze.json'))['sources']
        card = root/'autopilot.md'
        fields = run_control.card_fields(card)
        hosted = [rule for source in sources if source['kind'] == 'hosted'
                  for rule in source['rules'] if rule['required'] and rule['phase'] == 'completion']
        if not hosted and not run_control.state_files.local_probe(fields, card):
            gaps.append('Missing required hosted inventory')
            return result
        native = run_control.native_dependencies(root)
        remote = remote_criteria(sources)
        if remote is None:
            gaps.append('Conflicting remote ticket criteria')
            return result
        if native is not None:
            if not re.fullmatch(r'https?://[^/\s]+(?:/\S*)?', fields['board']):
                gaps.append('Invalid tracker URL')
                return result
            snapshot = read(os.environ['ZLOOP_NATIVE_BOARD'].encode())
            done = snapshot.get('done')
            if (not isinstance(done, list) or not done
                    or not all(isinstance(ticket, str) and ticket.strip() for ticket in done)
                    or len(set(done)) != len(done) or set(done) != set(native)
                    or set(native) != set(remote) or snapshot['criteria'] != remote):
                gaps.append('Tracker scope or completion changed')
                return result
        elif remote:
            gaps.append('Missing tracker binding')
            return result
        link = reviewer_link(page)
        if (build(root, head) != (data, page) or run_control.research(root, phase='pr') != binding
                or retained(root, 'reports/verification.html') != page
                or retained(root, 'reports/verification.json') != data
                or run_control.card_fields(card) != fields):
            gaps.append('Evidence changed during access check')
            return result
        result.update(sha256=sha(page), availability='reviewers' if link else 'owner only')
        if link:
            result['link'] = link
        elif owner:
            result['link'] = str(root/'reports/verification.html')
        if not link and fields.get('report-access') == 'remote':
            gaps.append('Reviewer access required')
            return result
        result.update(ok=True, verdict=PASS)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, sqlite3.Error):
        gaps.append('Restore verification inputs and recheck research')
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('render', 'check', 'publication', 'completion'))
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--head', required=True)
    parser.add_argument('--owner', action='store_true')
    parser.add_argument('--expected', type=Path)
    args = parser.parse_args()
    try:
        if not args.root.is_absolute() or (args.expected and not args.expected.is_absolute()):
            raise ValueError('absolute paths required')
        if args.action in ('publication', 'completion'):
            result = delivery(args.root, args.head, args.action, args.owner)
            print(json.dumps(result))
            return 0 if result['ok'] else 1
        code = run(args.action, args.root, args.head, args.expected)
    except (ValueError, OSError, TypeError, KeyError, AttributeError):
        code = 2
    if code == 2 or code and args.action == 'render':
        print('Verification inputs unusable' if code == 2 else 'Verification gaps or stale output', file=sys.stderr)
    return code


if __name__ == '__main__':
    sys.exit(main())

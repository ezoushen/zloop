"""Project the decision ledger and retained observations into a disposable research view."""
from collections import defaultdict
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import tempfile

from jsonschema import Draft202012Validator, FormatChecker


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f'duplicate {key}')
        result[key] = value
    return result


def parse(data):
    return json.loads(data, object_pairs_hook=unique)


def canonical(value):
    # Generated numeric fields are integers. Retained files are hashed verbatim.
    def ordered(obj, key=None):
        if isinstance(obj, dict):
            return {k: ordered(obj[k], k) for k in sorted(obj, key=lambda s: s.encode('utf-16be'))}
        if isinstance(obj, list):
            items = [ordered(item) for item in obj]
            if key not in ('decisions', 'unknowns', 'assumptions', 'command', 'steps', 'history'):
                items.sort(key=canonical)
            return items
        return obj
    return json.dumps(ordered(value), ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()


def schema(name):
    return parse((Path(__file__).resolve().parents[1] / 'schemas' / (name+'.schema.json')).read_text())


PACK = schema('research-pack')
ATTEMPT = schema('evidence')


def validate(obj, spec):
    error = next(Draft202012Validator(spec, format_checker=FormatChecker()).iter_errors(obj), None)
    if error:
        raise ValueError(f'{error.json_path} violates {error.validator}')


def ledger(text):
    rows = {}
    seen = set()
    for line in text.splitlines():
        if not line.strip().startswith('|'):
            continue
        cells = [s.strip() for s in line.strip().strip('|').split('|')]
        match = re.match(r'([a-zA-Z]+[0-9]+)(?=\s|\(|$)', cells[0])
        if match:
            identity = match[1]
            require(identity not in seen, f'duplicate row {identity}')
            seen.add(identity)
        if len(cells) < 3 or '{' not in cells[2]:
            continue
        require(match and len(cells) == 4, 'ambiguous ledger row')
        row = parse(cells[2][cells[2].index('{'):])
        kind = row['kind']
        require(kind in ('decision', 'unknown', 'assumption', 'override', 'use'), 'invalid kind')
        require(not {'id', 'choice', 'question'}.intersection(row), 'duplicate ledger fields')
        row['id'] = identity
        if kind not in ('override', 'use'):
            row['choice' if kind == 'decision' else 'question'] = cells[1]
        validate(row, PACK['$defs'][kind])
        require('gap' not in row or row['gap'] in row['evidence_ids'], f'unobserved gap for {identity}')
        rows[identity] = row
    return rows


def alignment(text):
    mapping = {}
    for line in text.splitlines():
        if not line.strip().startswith('{'):
            continue
        row = parse(line)
        outcome = row['outcome']
        require(outcome not in mapping and set(row) == {'outcome','tickets','decision_ids'}, f'ambiguous scope {outcome}')
        for key in ('tickets', 'decision_ids'):
            ids = row[key]
            require(isinstance(ids, list) and all(isinstance(i, str) and i.strip() for i in ids)
                    and len(ids) == len(set(ids)), f'invalid {key}')
        require(row['decision_ids'], 'unmapped outcome')
        mapping[outcome] = row
    require(mapping, 'missing alignment')
    return mapping


def retained(root, head, inventory, metadata=None):
    items = {}
    findings = []
    for path in (root/'reports/evidence').glob('*/*/*/evidence.json'):
        if path.parent.name != head and path.parents[2].name != 'research':
            continue

        def read(file):
            name = file.relative_to(root).as_posix()
            require(file.resolve() == root.resolve()/name and file.is_file(), f'invalid {name}')
            data = file.read_bytes()
            require(data, f'empty {name}')
            inventory[name] = sha256(data).hexdigest()
            return data

        attempt = parse(read(path))
        validate(attempt, ATTEMPT)
        datetime.fromisoformat(attempt['observed_at'].replace('Z', '+00:00'))
        require(list(path.parts[-4:-1]) == [attempt[k] for k in ('assignment','attempt','head')],
                'mismatched attempt identity')
        if attempt['assignment'] == 'research' and (path.parent/'finding.json').exists():
            finding = parse(read(path.parent/'finding.json'))
            if attempt['head'] == head:
                findings.append(finding)
        for item in attempt['items']:
            eid = item['evidence_id']
            require(eid not in items, f'duplicate {eid}')
            names = set()
            for artifact in item['artifacts']:
                file = path.parent/artifact['path']
                require(file not in names and file.name not in ('finding.json','evidence.json'), 'ambiguous file')
                names.add(file)
                require(sha256(read(file)).hexdigest() == artifact['sha256'], f'stale {eid}')
            items[eid] = item
            if metadata is not None:
                metadata[eid] = {k:v for k,v in attempt.items() if k != 'items'}
    require(len(findings) == 1, 'need one research finding at this head')
    return items, findings[0]


def covers(item, row):
    return {t['outcome'] for t in item['covers'] if t.get('question_id') == row['question_id']
            and t.get('hinge_id') == row['hinge_id']} & set(row['scope'])


def evaluate(rows, mapping, items, gaps):
    successors = defaultdict(list)
    states = defaultdict(dict)
    history = {}
    observations = defaultdict(set)
    for key, row in rows.items():
        kind = row['kind']
        scope = set(row['scope'])
        require(scope <= mapping.keys(), f'unmapped {key}')
        ids = row['evidence_ids']
        require(set(ids) <= items.keys(), f'missing evidence for {key}')
        if kind in ('override', 'use'):
            continue
        require(set(row.get('depends_on', [])) <= history.keys(), f'cyclic or missing dependency {key}')
        if kind == 'decision':
            judge = row['adjudication']
            require(set(ids) == set(judge['evidence_ids']) and row['source'].items() <= judge.items(),
                    f'unadjudicated {key}')
        targets = [covers(items[i], row) for i in ids]
        if ids:
            require(all(targets) and set.union(*targets) == scope, f'unrelated evidence for {key}')
        parent = row.get('supersedes') or row.get('reopens')
        if parent:
            require(parent in history, f'invalid predecessor {parent}')
            prior = rows[parent]
            require(set(prior['scope']) == scope and all(prior[k] == row[k] for k in
                    ('question_id','hinge_id','premise')), f'changed premise {key}')
            if 'reopens' in row:
                require(kind == 'unknown' and prior['kind'] == 'decision', f'invalid reopen {key}')
        for outcome in scope:
            identity = (outcome, row['question_id'], row['hinge_id'], row['premise'])
            seen = observations[identity]
            relevant = [items[i] for i in ids if outcome in covers(items[i], row)]
            if parent:
                require(any(item['observed'] not in seen and
                            all(a['sha256'] not in seen for a in item['artifacts'])
                            for item in relevant), f'no fresh observation {key}')
            for item in relevant:
                seen.add(item['observed'])
                seen.update(a['sha256'] for a in item['artifacts'])
        if parent:
            successors[parent].append(key)
        history[key] = row

    for outcome, entry in mapping.items():
        for key in entry['decision_ids']:
            require(key in history and outcome in rows[key]['scope'], f'bad mapping {outcome} {key}')
        mapped = set(entry['decision_ids'])
        active = set()
        choices = {}
        for key in history:
            row = rows[key]
            if outcome not in row['scope']:
                continue
            if key in mapped:
                mapped.update(successors[key])
            if len(successors[key]) > 1:
                states[outcome].update(dict.fromkeys(successors[key], 'blocked'))
            if row['kind'] == 'decision' and not any('supersedes' in rows[s] for s in successors[key]):
                if any(item['observed'] == row['kill_if'] and outcome in covers(item,row)
                       for item in items.values()):
                    states[outcome][key] = 'stopped'
            if successors[key]:
                continue
            if row['kind'] == 'decision':
                identity = (row['question_id'], row['hinge_id'], row['premise'])
                require(choices.setdefault(identity, row['choice']) == row['choice'],
                        f'competing decisions for {outcome}')
                active.add(key)
            elif 'reopens' in row or row['material']:
                states[outcome][key] = 'reopened' if 'reopens' in row else 'blocked'
        if not active & mapped:
            for key in entry['decision_ids']:
                states[outcome].setdefault(key, 'blocked')
    for gap in gaps:
        for outcome in gap['scope']:
            require(outcome in mapping, 'unknown gap scope')
            for key in mapping[outcome]['decision_ids']:
                states[outcome].setdefault(key, 'blocked')
    changed = True
    while changed:
        changed = False
        for key in history:
            for dep in rows[key].get('depends_on', []):
                for origin in rows[dep]['scope']:
                    for outcome in rows[key]['scope']:
                        for blocker in states[origin]:
                            if blocker not in states[outcome]:
                                states[outcome][blocker] = 'blocked'
                                changed = True
    return [dict(outcome=o, blocking_ids=sorted(states[o]),
                 state=next((s for s in ('stopped','reopened','blocked') if s in states[o].values()), 'ready'))
            for o in mapping]


def build(root, head):
    scope = root.name
    try:
        mapping = alignment((root/'alignment.md').read_text())
        scope = ', '.join(mapping)
        rows = ledger((root/'ledger.md').read_text())
        inventory = {'ledger': sha256(canonical({'history': list(rows.values())})).hexdigest(),
                     'alignment': sha256(canonical(mapping)).hexdigest()}
        metadata = {}
        items, finding = retained(root, head, inventory, metadata)
        prior = {r.get('supersedes') or r.get('reopens') for r in rows.values()}
        for key,row in rows.items():
            if key not in prior and row['kind'] == 'decision':
                require(all(metadata[i]['head'] == head for i in row['evidence_ids']),
                        f'{key} needs fresh evidence after target drift')
        require(set(finding) <= {'question','question_id','mode','consumers','facts','interpretation','gaps'},
                'unexpected finding fields')
        if finding['mode'] == 'light':
            require(len({t for entry in mapping.values() for t in entry['tickets']}) <= 2,
                    'light mode exceeds two tickets')
            if finding['gaps'] or any(c['coverage'] not in ('all','complete','local') or c.get('gap')
                                      for c in finding['consumers']) or any(
                    r.get('material') or r['kind'] == 'override' for r in rows.values()):
                finding['mode'] = 'full'
        for consumer in finding['consumers']:
            if 'gap' in consumer:
                finding['gaps'].append(dict(id='consumer-'+consumer['name'], scope=consumer.get('scope',list(mapping)),
                                            reason=consumer['gap'], next_probe='inspect '+consumer['name']))
        require(len({g['id'] for g in finding['gaps']}) == len(finding['gaps']), 'duplicate gap')
        outcomes = evaluate(rows,mapping,items,finding['gaps'])
        targets = defaultdict(set)
        for result in outcomes:
            outcome = result['outcome']
            chain = set(mapping[outcome]['decision_ids'])
            for key,row in rows.items():
                if row.get('supersedes') in chain or row.get('reopens') in chain:
                    chain.add(key)
                if key not in chain or row.get('question_id') != finding['question_id']:
                    continue
                if result['state'] == 'ready' and row['kind'] != 'decision':
                    continue
                for eid in row['evidence_ids']:
                    if outcome in covers(items[eid],row):
                        targets[eid].add(outcome)
        for group in ('facts','consumers'):
            supported = set()
            for entry in finding[group]:
                if group == 'consumers' and entry['coverage'] == 'partial':
                    require(entry.get('gap'), 'partial consumer needs a gap')
                affected = set(entry.get('scope', []))
                require(affected <= mapping.keys(), 'unmapped consumer')
                cited = set()
                for eid in entry['evidence_ids']:
                    require(targets[eid], f'unrelated citation {eid}')
                    cited.update(targets[eid])
                if entry.get('gap'):
                    if not affected:
                        require(len(mapping) == 1, 'gap needs consumer scope')
                        affected = set(mapping)
                    require(not cited or cited & affected, 'unrelated gap')
                else:
                    require(affected <= cited, 'unsupported consumer scope')
                supported.update(affected or cited)
            require(supported == mapping.keys(),
                    f'incomplete {group}')
        require(len({c['name'] for c in finding['consumers']}) == len(finding['consumers']), 'duplicate consumer')
        result = dict(finding, schema=1, slug=root.name, head=head, scope=list(mapping),
                      input_sha256=sha256(canonical({'history': sorted(inventory.items())})).hexdigest(),
                      outcomes=outcomes)
        for kind in ('decision','assumption','unknown'):
            result[kind+'s'] = [r for r in rows.values() if r['kind'] == kind]
        validate(result, PACK)
        return result
    except (ValueError, KeyError, OSError, TypeError, AttributeError, IndexError) as error:
        raise ValueError(f'{scope}: {error} — next probe: verify alignment, ledger and retained research at {head}') from error


def render(root, head):
    result = build(root, head)
    target = root/'reports/research.json'
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as temp:
        temp.write(canonical(result))
    Path(temp.name).replace(target)
    return result


def equivalence(root, pin, head):
    repo = root.parent.parent if root.parent.name == '.scratch' else root
    def tree(commit):
        require(isinstance(commit, str) and re.fullmatch('[0-9a-f]{40}', commit), 'Expected a full Git pin')
        result = subprocess.run(['git','-C',str(repo),'--no-replace-objects','show','-s','--format=%T',commit],
                                capture_output=True, text=True)
        require(not result.returncode and result.stdout.strip(), 'Restore both research commits')
        return result.stdout.strip()
    original = tree(pin)
    require(original == tree(head), 'Tree changed, reopen affected premises and retain fresh evidence')
    return dict(pin=pin, head=head, tree=original)


def reassess(root, head):
    """Preserve the original attempt and pack while recording a verified tree comparison."""
    pin = parse((root/'reports/research.json').read_bytes())['head']
    proof = equivalence(root, pin, head)
    result = check(root, pin)
    proof['input_sha256'] = result['input_sha256']
    target = root/'reports/research-equivalence.json'
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as temp:
        temp.write(canonical(proof))
    Path(temp.name).replace(target)
    return result


def check(root, head):
    proof = root/'reports/research-equivalence.json'
    target = root/'reports/research.json'
    expected = None
    if proof.is_file() and target.is_file():
        record = parse(proof.read_bytes())
        pack = parse(target.read_bytes())
        require(isinstance(record, dict) and isinstance(pack, dict), 'Invalid reassessment or pack')
        if pack.get('head') != head and record.get('head') == head:
            expected = equivalence(root, pack.get('head'), head)
            head = expected['pin']
    result = build(root, head)
    if expected:
        require(record == dict(expected, input_sha256=result['input_sha256']), 'Reassess changed research inputs')
    require(target.is_file() and target.read_bytes() == canonical(result),
            f"{result['scope']}: missing or stale pack — next probe: regenerate from retained inputs")
    return result


def append(path, row, *, annotation='', locked=False):
    """Serialize all callers on the ledger sibling lock, preserving the original bytes."""
    import fcntl
    import os

    if not locked:
        with path.with_name(path.name+'.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return append(path, row, annotation=annotation, locked=True)
    fields = row.copy()
    key = fields.pop('id')
    label = fields.pop('choice', fields.pop('question', fields['kind']))
    require(not any(c in label+annotation for c in '|\r\n'), 'invalid ledger cell')
    require(not annotation or re.fullmatch(r'\([^()]+\)', annotation), 'invalid annotation')
    hinge = canonical(fields).decode().replace('|', r'\u007c')
    original = path.read_bytes() if path.exists() else b''
    line = f'| {key} {annotation} | {label} | {hinge} | |\n'
    data = original + (b'\n' if original and not original.endswith(b'\n') else b'') + line.encode()
    require(canonical(ledger(data.decode())[key]) == canonical(row), 'ambiguous row')
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        temp.write(data)
        temp.flush()
        os.fsync(temp.fileno())
    Path(temp.name).replace(path)


def bind(root, head, board, selected):
    """Resolve local or refreshed native ticket IDs and their predecessor closure."""
    result = check(root, head)
    mapping = alignment((root/'alignment.md').read_text())
    owners = defaultdict(set)
    for outcome, entry in mapping.items():
        for ticket in entry['tickets']:
            owners[ticket].add(outcome)
    require(set(owners) == set(board), f'{root.name}: scope changed, next probe: reconcile alignment and board')
    closure = set()
    visiting = set()

    def visit(ticket):
        require(ticket in board and ticket not in visiting, f'{ticket}: check dependencies and scope')
        if ticket in closure:
            return
        visiting.add(ticket)
        for parent in board[ticket]:
            visit(parent)
        closure.add(ticket)
        visiting.remove(ticket)

    for ticket in selected:
        visit(ticket)
    scope = set().union(*(owners[t] for t in closure))
    if not selected:
        scope = set(mapping)
    rows = ledger((root/'ledger.md').read_text())
    while True:
        prior = scope.copy()
        for row in rows.values():
            if scope.intersection(row['scope']):
                for dep in row.get('depends_on', []):
                    scope.update(rows[dep]['scope'])
        if prior == scope:
            break
    blocked = [o for o in result['outcomes'] if o['outcome'] in scope and o['state'] != 'ready']
    if blocked:
        raise ValueError(f'{blocked}: next probe: resolve blocking premises in the ledger')
    decisions = [r for r in rows.values() if scope.intersection(r['scope'])]
    evidence = {i for r in decisions for i in r['evidence_ids']}
    metadata = {}
    pin = result['head']
    items, finding = retained(root, pin, {}, metadata)
    inputs = dict(head=pin, history=decisions, finding=finding, attempts={i:metadata[i] for i in evidence}, items=[items[i] for i in evidence],
                  mapping=[mapping[o] for o in scope], dependencies={t:board[t] for t in closure})
    require(check(root, head) == result, 'Research changed during admission, retry')
    return dict(sha256=sha256(canonical(inputs)).hexdigest(), decisions=[r['id'] for r in decisions])


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('render','check','append','reassess'))
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--head')
    parser.add_argument('--row', type=Path)
    args = parser.parse_args()
    if args.action == 'append':
        if not args.row:
            parser.error('append requires --row')
        append(args.root/'ledger.md', parse(args.row.read_bytes()))
        return
    if not args.head:
        parser.error('render, check and reassess require --head')
    try:
        result = {'render':render, 'check':check, 'reassess':reassess}[args.action](args.root, args.head)
    except (ValueError, OSError) as error:
        parser.exit(2, str(error)+'\n')
    print(canonical(dict(path=str(args.root/'reports/research.json'), pack=result)).decode())
    if any(row['state'] != 'ready' for row in result['outcomes']):
        raise SystemExit(1)


if __name__ == '__main__':
    main()

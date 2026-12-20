"""Project the decision ledger and retained observations into a disposable research view."""
from collections import defaultdict
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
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


def retained(root, head, inventory):
    items = {}
    findings = []
    for path in (root/'reports/evidence').glob('*/*/*/evidence.json'):
        if path.parent.name != head:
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
            findings.append(parse(read(path.parent/'finding.json')))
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
    require(len(findings) == 1, 'need one research finding at this head')
    return items, findings[0]


def covers(item, row):
    return {t['outcome'] for t in item['covers'] if t.get('question_id') == row['question_id']
            and t.get('hinge_id') == row['hinge_id']} & set(row['scope'])


def evaluate(rows, mapping, items, gaps):
    successors = defaultdict(list)
    states = defaultdict(dict)
    history = {}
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
            old = history[parent]
            fresh = [items[i] for i in ids if any(a['sha256'] not in old for a in items[i]['artifacts'])]
            require(scope <= set().union(*(covers(item,row) for item in fresh)), f'no fresh observation {key}')
            successors[parent].append(key)
        history[key] = {a['sha256'] for i in ids for a in items[i]['artifacts']}
        if parent:
            history[key].update(history[parent])

    for outcome, entry in mapping.items():
        for key in entry['decision_ids']:
            require(key in history and outcome in rows[key]['scope'], f'bad mapping {outcome} {key}')
        mapped = set(entry['decision_ids'])
        active = set()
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
        items, finding = retained(root, head, inventory)
        require(set(finding) <= {'question','question_id','mode','consumers','facts','interpretation','gaps'},
                'unexpected finding fields')
        for group in ('facts','consumers'):
            for entry in finding[group]:
                for eid in entry['evidence_ids']:
                    require(any(t.get('question_id') == finding['question_id'] and t['outcome'] in mapping
                                for t in items[eid]['covers']), f'unrelated citation {eid}')
        require(len({c['name'] for c in finding['consumers']}) == len(finding['consumers']), 'duplicate consumer')
        result = dict(finding, schema=1, slug=root.name, head=head, scope=list(mapping),
                      input_sha256=sha256(canonical({'history': sorted(inventory.items())})).hexdigest(),
                      outcomes=evaluate(rows,mapping,items,finding['gaps']))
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


def check(root, head):
    result = build(root, head)
    target = root/'reports/research.json'
    require(target.is_file() and target.read_bytes() == canonical(result),
            f"{result['scope']}: missing or stale pack — next probe: regenerate from retained inputs")
    return result

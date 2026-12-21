"""Offline historical replay. Run from the repository root with the plugin interpreter."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT/'scripts'))
import research_pack as pack
import next_tickets

LEGACY = '95f9553f5f55430e613f97c09c314e4a01b0d809'
HELPER = '5bdc7b451d9097245f776d667183427ecda9a2bd'
TURN = '009940f89334d36185fd1419dcd0e394436dbbd0'
TRACER = 'f252fb365545efcd03ffe4ab300a20b57075320f'
FIX = '702cf139af9cb23965471c3bc8c9b02c77b890b3'


def source(ref, path):
    return subprocess.check_output(['git','show',f'{ref}:{path}'], cwd=ROOT)


def host(ref, later):
    # Load the historical verifier in isolation. Only the host readback, clock and card are synthetic.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        inputs = {}
        for script in ('human_intent', 'run_control'):
            name = f'scripts/{script}.py'
            data = source(ref, name)
            inputs[name] = sha256(data).hexdigest()
            (root/f'{script}.py').write_bytes(data)
        program = """
import json, os, time
from datetime import datetime, timezone
from pathlib import Path
import human_intent as h
import run_control as c
h.t3_credential = lambda: True
card = Path('fixture.md')
words = 'autopilot --take-over'
answers = []
command = '$autopilot --take-over continue'
for n in range(2):
    text = f'## State\\nhistory: {n}\\n'
    card.write_text(text)
    item = dict(text=command, itemId=str(n), messageId=str(n), textTruncated=False,
                createdBy='user', visibility='local', creationSource='web')
    run = dict(runId=str(n), requestedAt=datetime.now(timezone.utc).isoformat())
    h.current_item = lambda thread: (run, item)
    if LATER:
        h.human_turn('fixture', lambda s: '--take-over' in (c.take_over_flags(s) or []), time.time()-1)
        answers.append(1)
    else:
        def verify():
            return h.verify(card,text,'take-over',words,'fixture',provider_sessions=['pi'])
        try:
            verify()
            raise AssertionError('expected challenge')
        except h.WaitingOnUser as error:
            item['text'] = str(error).split('exactly:\\n')[-1]
        proof = verify()
        if n:
            assert proof['challenge'] != previous
        previous = proof['challenge']
        answers.append(2)
print(json.dumps(answers))
"""
        env = dict(PATH=os.environ['PATH'], T3CODE_THREAD_ID='fixture', PYTHONPATH=str(ROOT/'scripts'))
        fixture = f'LATER={later}\n'+program
        inputs['fixture'] = sha256(fixture.encode()).hexdigest()
        answers = subprocess.check_output([sys.executable,'-B','-c',fixture],env=env,cwd=root)
        return json.loads(answers), inputs


PROBE = """import os,subprocess
os.environ.clear()
subprocess.run(['git','version'],check=True,stdout=subprocess.DEVNULL)
"""


def trace(code):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root/'sitecustomize.py').write_bytes(code)
        log = root/'events'
        result = subprocess.run([sys.executable,'-B','-c',PROBE], capture_output=True, cwd=root,
                                env=dict(PATH=os.environ['PATH'], PYTHONPATH=tmp, SPAWN_LOG=str(log)))
        return dict(exit=result.returncode, events=log.read_text().splitlines() if log.exists() else [],
                    error=result.stderr.decode().splitlines()[-1:])


def intent(root, head, question, ticket, observed, inputs, *, provisional=False, prior=None):
    identity = 'D2' if prior else 'D1'
    eid = 'E2' if prior else 'E1'
    target = dict(outcome=ticket, question_id='Q1', hinge_id='H1')
    path = root/'reports/evidence/research'/eid/head
    path.mkdir(parents=True)
    data = pack.canonical(observed)
    (path/'result.json').write_bytes(data)
    digest = sha256(data).hexdigest()
    artifact = dict(path='result.json', sha256=digest, role='observation', media_type='application/json')
    level = 'observation' if provisional or prior else 'execution'
    rerun = (dict(steps=['Run replay.py with the pinned host fixture'],observer='synthetic host')
             if level == 'observation' else dict(command=['python3','-B','-c',observed['probe']],
               cwd='.',preconditions=['load the pinned tracer as sitecustomize'],
               exit_code=observed['exit'],duration_ms=observed['duration_ms']))
    item = dict(evidence_id=eid,level=level,source=head,observed=json.dumps(observed),covers=[target],
                artifacts=[artifact],rerun=rerun)
    attempt = dict(schema=1,assignment='research',attempt=eid,head=head,base=head,
                   observed_at=datetime.now(timezone.utc).isoformat().replace('+00:00','Z'),
                   environment=dict(platform=sys.platform,tools=[sys.version.split()[0]],input_digests=list(inputs.values())),
                   items=[item])
    (path/'evidence.json').write_bytes(pack.canonical(attempt))
    finding = dict(mode='full' if level=='observation' else 'light',question=question,question_id='Q1',
                   consumers=[dict(name=ticket,coverage='all',evidence_ids=[eid])],
                   facts=[dict(statement=item['observed'], evidence_ids=[eid])],gaps=[])
    (path/'finding.json').write_bytes(pack.canonical(finding))
    actor = dict(actor='agent',reference='fixture adjudication')
    row = dict(id=identity,source=actor,scope=[ticket],question_id='Q1',hinge_id='H1',premise=question,
               reopen_if='consumer changes',evidence_ids=[eid])
    if provisional:
        row.update(kind='unknown',question=question,material=True,impact='route choice',probe='compare turn proof')
    else:
        row.update(kind='decision',choice='use typed turn' if prior else 'capture path before replacement',
                   depends_on=[],kill_if='probe contradicts result',
                   adjudication=dict(**actor,rationale='observed the deciding scenario',evidence_ids=[eid]))
    if prior:
        row.update(supersedes='D1',why_changed='one message on both turns under the new proof')
    pack.append(root/'ledger.md', row)
    (root/'alignment.md').write_bytes(pack.canonical(dict(outcome=ticket,decision_ids=['D1'],tickets=[ticket])))
    result = pack.render(root, head)
    if not provisional:
        pack.bind(root,head,{ticket:[]},[ticket])
    return result['outcomes'][0]['state']


def tracer_inputs(code):
    return {'benchmarks/spawn_trace.py':sha256(code).hexdigest(), 'probe':sha256(PROBE.encode()).hexdigest()}


def small(code, enabled):
    with tempfile.TemporaryDirectory() as tmp:
        start = time.perf_counter_ns()
        question = 'Does the spawn log path survive environment replacement?'
        if enabled:
            before = time.perf_counter_ns()
            observed = trace(code)
            assert observed['error'] == ["KeyError: 'SPAWN_LOG'"]
            observed.update(duration_ms=(time.perf_counter_ns()-before)//1000000, probe=PROBE)
            assert intent(Path(tmp),TRACER,question,'tracer/01',observed,tracer_inputs(code)) == 'ready'
        choice = 'capture path before replacement'
        ticket = dict(ticket='tracer/01', status='ready', touches=['benchmarks/spawn_trace.py'],
                      blocked_by=[], path='01-tracer.md')
        (Path(tmp)/'01-tracer.md').write_text(question+'\n'+choice)
        ready = next_tickets.ungated_ready({'tracer/01':ticket})
        assert [r['ticket'] for r in ready] == ['tracer/01']
        return time.perf_counter_ns()-start


def main():
    if not __debug__:
        raise RuntimeError('Run with assertions enabled')
    for ref, parent in [(HELPER,LEGACY),(FIX,TRACER)]:
        assert subprocess.check_output(['git','rev-parse',ref+'^'],cwd=ROOT).decode().strip() == parent
    before, first_inputs = host(LEGACY, False)
    code = source(TRACER,'benchmarks/spawn_trace.py')
    start = time.perf_counter_ns()
    original = trace(code)
    duration_ms = (time.perf_counter_ns()-start)//1000000
    assert original['exit'] == 1 and not original['events']
    assert original['error'] == ["KeyError: 'SPAWN_LOG'"]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)/'takeover'
        question = 'Can the host attribute two successive one-message take-overs?'
        assert intent(root,LEGACY,question,'takeover',before,first_inputs,provisional=True) == 'blocked'
        blocked = json.loads((root/'reports/research.json').read_bytes())
        original_files = {p:p.read_bytes() for p in (root/'reports/evidence').rglob('*') if p.is_file()}
        # Only now open the later evidence.
        after, second_inputs = host(TURN, True)
        assert before == [2,2] and after == [1,1]
        assert b'pi_take_over.py' in source(HELPER,'hosts/pi/bootstrap.ts')
        assert b'pi_take_over.py' not in source(TURN,'hosts/pi/bootstrap.ts')
        assert b"'confirmation', words" in source(TURN,'scripts/autopilot_card.py')
        assert intent(root,TURN,question,'takeover',after,second_inputs,prior=True) == 'ready'
        resolved = json.loads((root/'reports/research.json').read_bytes())
        assert all(p.read_bytes() == data for p,data in original_files.items())
        assert blocked['head'] == LEGACY and resolved['head'] == TURN
        attempts = [json.loads(p.read_bytes()) for p in sorted(root.rglob('evidence.json'))]
        findings = [json.loads(p.read_bytes()) for p in sorted(root.rglob('finding.json'))]
        assert len(attempts) == len(findings) == 2
        for attempt, ref, inputs in zip(attempts, (LEGACY,TURN), (first_inputs,second_inputs)):
            assert attempt['head'] == attempt['base'] == attempt['items'][0]['source'] == ref
            assert sorted(inputs.values()) == attempt['environment']['input_digests']
            for script in ('scripts/human_intent.py','scripts/run_control.py'):
                assert inputs[script] == sha256(source(ref,script)).hexdigest()
    with tempfile.TemporaryDirectory() as tmp:
        evidence = dict(original, duration_ms=duration_ms, probe=PROBE)
        assert intent(Path(tmp)/'tracer', TRACER, 'Does the spawn log path survive environment replacement?',
                      'tracer/01', evidence, tracer_inputs(code)) == 'ready'
        tracer_attempt = json.loads(next(Path(tmp).rglob('evidence.json')).read_bytes())
        light = json.loads((Path(tmp)/'tracer/reports/research.json').read_bytes())
        assert light['mode'] == 'light'
    fixed = trace(source(FIX,'benchmarks/spawn_trace.py'))
    assert fixed == dict(exit=0, events=['git version'], error=[])
    for enabled in (False,True):
        small(code, enabled)
    pairs = []
    for n in range(30):
        pair = {str(int(on)):small(code,on) for on in (bool(n%2),not bool(n%2))}
        pairs.append(dict(first=n%2,off_ns=pair['0'],on_ns=pair['1'],added_ns=pair['1']-pair['0']))
    delta = sorted(p['added_ns'] for p in pairs)
    result = dict(takeover=dict(E1=before,E2=after,before=blocked,after=resolved,attempts=attempts,
                                findings=findings,inputs=[first_inputs,second_inputs]),
                  tracer=dict(inputs=tracer_inputs(code),E1=evidence,fix=fixed,pack=light,attempt=tracer_attempt),pairs=pairs,
                  median_ns=median(delta),p95_ns=delta[math.ceil(.95*len(delta))-1],
                  workers=0,model_turns=0,owner_prompts=0,platform=sys.platform,python=sys.version.split()[0])
    print(json.dumps(result,indent=2))
    if result['p95_ns'] > 10**9:
        raise SystemExit(1)


if __name__ == '__main__':
    main()

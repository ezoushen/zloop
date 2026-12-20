"""Exercise the private to offline boundary."""
import tempfile
import unittest
from pathlib import Path

import test_claim_inventory as inventory
import verification as v


class Contract(unittest.TestCase):
    def setUp(self):
        self.case = inventory.Contract()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.case.fixture()
        self.root = self.case.root
        self.reports = self.root / 'reports'
        self.state = self.case.state
        self.scope = self.case.scope
        self.head = self.case.head
        self.save()

    def save(self):
        for name, data in [('inventory', self.scope), ('observations', self.state)]:
            (self.reports / (name+'.json')).write_bytes(v.canonical(data))

    def test_safe_export(self):
        report = self.case.resolve('VERIFIED')
        raw = v.canonical(report)
        public = v.build(self.root, self.head)[0] if hasattr(v, 'build') else raw
        self.assertNotIn(b'loaded', public)
        self.assertIn(b'NOT VERIFIED', public)

    def approve(self, content=b'loaded', steps=None):
        report = self.case.resolve('VERIFIED')
        key = v.sha(content)
        folder = self.reports / 'exports'
        folder.mkdir(exist_ok=True)
        (folder / key).write_bytes(content)
        policy = dict(version=1, reviewer='reviewer', audience='owner', fields=sorted(report),
                      snapshot=v.digest(report), rerun={'E1': steps or ['open','close','open']},
                      exports={v.sha(b'loaded'): dict(sha256=key, adequate=True, media_type='text/plain')})
        (self.reports/'approval.json').write_bytes(v.canonical(policy))

    def test_order_escaping_and_check(self):
        self.approve(b'<script>example</script>')
        self.assertEqual(v.run('render', self.root, self.head), 0)
        data, html = v.build(self.root, self.head)
        self.assertEqual(v.read(data)['evidence'][0]['rerun'], ['open','close','open'])
        self.assertIn(b'<li>open</li><li>close</li><li>open</li>', html)
        self.assertIn(b'&lt;script&gt;', html)
        self.assertNotIn(b'<script>', html)
        self.assertEqual(v.run('check', self.root, self.head), 0)
        path = self.reports/'verification.html'
        path.write_bytes(b'<a href="#broken">')
        before = {p:p.stat().st_mtime_ns for p in self.root.rglob('*')}
        self.assertEqual(v.run('check', self.root, self.head), 1)
        self.assertEqual(before, {p:p.stat().st_mtime_ns for p in self.root.rglob('*')})
        path.unlink()
        self.assertEqual(v.run('check', self.root, self.head), 1)
        self.assertFalse(path.exists())

    def test_disclosure_and_visual(self):
        for unsafe in ('TOKEN=hidden', '/Users/private', 'https://example.test/?key=hidden',
                       '--password hidden', 'Bearer hidden','captured:/Users/example/private.txt','(https://hidden)','a=hidden','run -x hidden'):
            for kwargs in (dict(content=unsafe.encode()), dict(steps=[unsafe])):
                self.approve(**kwargs)
                for data in v.build(self.root, self.head):
                    self.assertNotIn(unsafe.encode(), data)
                    self.assertIn(b'NOT VERIFIED', data)
        self.case.rule['visual'] = True
        self.save()
        self.approve(b'screenshot.png')
        self.assertEqual(v.run('render', self.root, self.head), 1)

    def test_snapshot_and_order(self):
        self.approve()
        path = self.reports/'approval.json'
        policy = v.read(path.read_bytes())
        pair = v.build(self.root,self.head)
        policy['fields'].reverse()
        path.write_bytes(v.canonical(policy))
        self.assertEqual(pair,v.build(self.root,self.head))
        policy['snapshot'] = '0'*64
        path.write_bytes(v.canonical(policy))
        self.assertEqual(v.run('render',self.root,self.head),1)

    def test_no_unapproved_metadata(self):
        self.case.rule.update(decision_ids=['ClientName123'], expected='PrivateExpected', rule='PrivateRule')
        self.scope.update(slug='PrivateSlug')
        self.state['research_sha256'] = 'd'*64
        self.save()
        for data in v.build(self.root,self.head):
            for sentinel in ('ClientName123','PrivateExpected','PrivateRule','PrivateSlug',self.head,
                             self.scope['base'],self.case.source['criteria'],self.state['research_sha256']):
                self.assertNotIn(sentinel.encode(),data)

    def test_removed_contradiction(self):
        self.approve()
        self.assertEqual(v.run('render',self.root,self.head),0)
        self.case.add_attempt('2','failed')
        self.save()
        for data in v.build(self.root,self.head):
            self.assertIn(b'Contrary result',data)
        self.state['attempts'].pop()
        self.state['judgments'].pop()
        self.save()
        for action in ('check','render'):
            self.assertEqual(v.run(action,self.root,self.head),1)

    def test_visual_sides(self):
        import io
        from PIL import Image
        png = io.BytesIO()
        Image.new('RGBA',(2,2),'green').save(png,format='PNG')
        data = png.getvalue()
        self.case.rule.update(visual=True,comparison=True)
        path = self.case.log.parent/'evidence.json'
        attempt = v.read(path.read_bytes())
        artifacts = attempt['items'][0]['artifacts']
        artifacts[0]['role'] = 'baseline'
        other = self.case.log.with_name('other')
        other.write_bytes(b'after')
        artifacts.append(dict(artifacts[0],role='candidate',path='other',sha256=v.sha(b'after')))
        path.write_bytes(v.canonical(attempt))
        self.state['attempts'][0]['sha256'] = v.digest(attempt)
        self.state['judgments'][0]['digests'] = sorted(a['sha256'] for a in artifacts)
        self.save()
        self.approve(data)
        path = self.reports/'approval.json'
        policy = v.read(path.read_bytes())
        exports = policy['exports']
        exports[v.sha(b'loaded')].update(media_type='image/png',pixels_reviewed=True)
        key = v.sha(b'candidate.png')
        (self.reports/'exports'/key).write_bytes(b'candidate.png')
        exports[v.sha(b'after')] = dict(sha256=key,adequate=True,media_type='text/plain')
        path.write_bytes(v.canonical(policy))
        self.assertEqual(v.run('render',self.root,self.head),1)
        exports[v.sha(b'after')] = exports[v.sha(b'loaded')]
        path.write_bytes(v.canonical(policy))
        self.assertEqual(v.run('render',self.root,self.head),0)

    def test_canonical_pending_scope(self):
        c = self.case
        c.ticket.write_text(c.ticket.read_text() + '- [ ] hosted\n      Verify (agent): CI\n')
        c.source.update(ticket='fx/01', criteria=v.check_receipts.criteria(c.ticket)['criteria'],
                        rules=[c.rule, dict(c.rule, phase='completion')])
        key = dict(ticket='fx/01', criteria=c.source['criteria'], criterion=1)
        path = c.log.parent/'evidence.json'
        attempt = v.read(path.read_bytes())
        attempt['items'][0]['covers'] = [key]
        path.write_bytes(v.canonical(attempt))
        self.state['attempts'][0]['sha256'] = v.digest(attempt)
        self.state['judgments'][0]['key'] = key
        self.save()
        self.approve()
        report = v.read(v.build(self.root, self.head)[0])
        self.assertEqual(report['verdict'], v.PASS)
        self.assertEqual([r['verdict'] for r in report['claims']], [v.PASS, v.FAIL])
        self.assertEqual(report['gaps'][0]['scope'], ['fx/01'])
        self.assertEqual(report['claims'][0]['wording'], 'loads')
        for unsafe in ('/Users/example/private.txt', 'fx/02', '../01'):
            private = c.resolve('VERIFIED')
            private['gaps'][0]['scope'] = [unsafe]
            approval = self.reports/'approval.json'
            policy = v.read(approval.read_bytes())
            policy['snapshot'] = v.digest(private)
            approval.write_bytes(v.canonical(policy))
            with self.assertRaises(ValueError):
                v.approve(self.root, private, self.scope, self.state)

    def test_wal_check(self):
        self.check_wal(alias=False)

    def test_wal_alias(self):
        self.check_wal(alias=True)

    def check_wal(self, alias):
        import sqlite3
        from contextlib import closing
        c = self.case
        c.integrated()
        self.root, self.head = c.root, c.head
        self.scope, self.state = c.scope, c.state
        self.reports = self.root/'reports'
        self.save()
        self.approve()
        db = self.reports/'workers.sqlite'
        with closing(sqlite3.connect(db)) as writer:
            self.assertEqual(writer.execute('pragma journal_mode=wal').fetchone(), ('wal',))

        def snapshot():
            return {p: p.read_bytes() for p in self.reports.rglob('*') if p.is_file()}

        before = snapshot()
        self.assertEqual(v.run('check', self.root, self.head), 1)
        self.assertEqual(set(snapshot()), set(before))
        self.assertEqual(snapshot(), before)
        self.assertEqual(v.run('render', self.root, self.head), 0)
        physical = db
        if alias:
            physical = db.rename(db.with_name('active.sqlite'))
            db.symlink_to(physical.name)
        with closing(sqlite3.connect(db)) as writer:
            writer.execute('delete from attempts')
            writer.commit()
            self.assertEqual(writer.execute('select count(*) from attempts').fetchone(), (0,))
            self.assertGreater(Path(str(physical)+'-wal').stat().st_size, 0)
            before = snapshot()
            self.assertEqual(v.run('check', self.root, self.head), 1)
            self.assertEqual(snapshot(), before)

    def test_portable_pair(self):
        import shutil
        self.case.add_attempt('2','loaded')
        self.save()
        self.approve()
        path = self.reports/'approval.json'
        policy = v.read(path.read_bytes())
        policy['rerun']['E2'] = ['open','close','open']
        path.write_bytes(v.canonical(policy))
        expected = v.build(self.root, self.head)
        self.assertEqual(v.read(expected[0])['verdict'], 'VERIFIED')
        self.case.rule['decision_ids'] = ['D2','D1']
        self.state['ready'] = ['D2','D1']
        self.save()
        self.approve()
        policy = v.read(path.read_bytes())
        policy['rerun']['E2'] = ['open','close','open']
        path.write_bytes(v.canonical(policy))
        expected = v.build(self.root,self.head)
        self.assertEqual(v.read(expected[0])['verdict'],'VERIFIED')
        self.case.rule['decision_ids'].reverse()
        self.state['ready'].reverse()
        self.state['attempts'].reverse()
        self.state['judgments'].reverse()
        self.save()
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp)/'copy'
            shutil.copytree(self.root, copy)
            self.assertEqual(expected, v.build(copy, self.head))
            (copy/'reports/exports'/v.sha(b'loaded')).write_bytes(b'changed')
            self.assertEqual(v.run('render', copy, self.head), 1)


if __name__ == '__main__':
    unittest.main()

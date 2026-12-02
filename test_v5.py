import tempfile, unittest
from pathlib import Path
import bot,bills
from cloud import CloudSync,DurableTelegram
from test_v4 import FakeTelegram
class FakeBackend:
    def __init__(self): self.head=None; self.chunks={}; self.fail=False; self.puts=0
    def manifest(self): return self.head
    def read(self,key): return self.chunks[key]
    def put(self,key,data):
        if self.fail: raise RuntimeError('injected')
        self.chunks[key]=data; self.puts+=1
    def publish(self,old,new):
        if self.fail or old!=self.head: raise RuntimeError('conflict')
        self.head=new
    def remove(self,keys):
        for k in keys: self.chunks.pop(k,None)
class CloudTests(unittest.TestCase):
    def test_redeploy(self):
        b=FakeBackend(); s=bot.Store(':memory:'); sync=CloudSync(b,s)
        d=dict(name='Test Customer',date='2026-12-02',number='B123',address='Sample',mobile='9876543210',codes=['GL43U4D3FG'],uncertain=[],key='1')
        bills.stage(s,d,'bill.jpg','image/jpeg',b'fake-image'*100000)
        self.assertIsNone(bills.commit(s,d,bot.CATALOG,'new',11)); s.set('offset',12); sync.flush()
        s2=bot.Store(':memory:'); CloudSync(b,s2,require_existing=True)
        self.assertEqual(s2.summary('2026-12')['total'],38941); self.assertEqual(s2.get('offset'),'12')
        self.assertEqual(s2.db.execute('SELECT mobile FROM bills').fetchone()[0],'9876543210')
        tg=FakeTelegram(); bills.original(tg,s2,1,1); self.assertEqual(tg.calls[-1][2]['document'][1],b'fake-image'*100000)
        self.assertTrue(bot.pdf_report(s2,'2026-12').startswith(b'%PDF'))
    def test_import_and_no_reset(self):
        b=FakeBackend()
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'old.db'; old=bot.Store(path); old.add(bot.BY_CODE['GL43U4D3FG'],10,date='2026-12-01'); old.db.close()
            s=bot.Store(':memory:'); CloudSync(b,s,path)
            s2=bot.Store(':memory:'); CloudSync(b,s2,path); self.assertEqual(s2.summary('2026-12')['qty'],1)
        with self.assertRaises(RuntimeError): CloudSync(FakeBackend(),bot.Store(':memory:'),require_existing=True)
    def test_fail_before_ack(self):
        b=FakeBackend(); s=bot.Store(':memory:'); sync=CloudSync(b,s); t=FakeTelegram(); tg=DurableTelegram(t,sync)
        s.add(bot.BY_CODE['GL43U4D3FG'],1,date='2026-12-01'); b.fail=True
        with self.assertRaises(SystemExit): tg.send(1,'Saved')
        self.assertFalse(t.sent); b.fail=False
        s2=bot.Store(':memory:'); CloudSync(b,s2); self.assertEqual(s2.summary('2026-12')['qty'],0)
    def test_stale_writer(self):
        b=FakeBackend(); a=bot.Store(':memory:'); sa=CloudSync(b,a); c=bot.Store(':memory:'); sc=CloudSync(b,c)
        a.set('x','a'); sa.flush(); c.set('x','b')
        with self.assertRaises(RuntimeError): sc.flush()
        d=bot.Store(':memory:'); CloudSync(b,d); self.assertEqual(d.get('x'),'a')
if __name__=='__main__': unittest.main()

import sqlite3, tempfile, unittest
from pathlib import Path
import bot, bills

class FakeTelegram:
    def __init__(self): self.sent=[]; self.calls=[]
    def send(self,chat,text,keyboard=None): self.sent.append((chat,text,keyboard))
    def call(self,method,params=None,files=None): self.calls.append((method,params,files))

class V4Tests(unittest.TestCase):
    def setUp(self): self.store=bot.Store(':memory:'); self.tg=FakeTelegram()
    def draft(self,number='TEST001',mobile='9876543210'):
        return dict(name='Sample Customer',date='2026-12-02',number=number,address='Sample Address',mobile=mobile,codes=['GL43U4D3FG'],uncertain=[],key='1')
    def test_search_retrieve_and_duplicate(self):
        for i in range(2):
            d=self.draft('TEST00'+str(i)); bills.stage(self.store,d,'original_bill.jpg','image/jpeg',b'sample file '+bytes([i]))
            self.assertIsNone(bills.commit(self.store,d,bot.CATALOG,'new',100+i))
        self.assertEqual(self.store.summary('2026-12')['qty'],2)
        self.assertEqual(self.store.summary('2026-12')['total'],77882)
        bills.history(self.tg,self.store,1,'9876543210',bot.money)
        self.assertIn('Bills: 2',self.tg.sent[-1][1]); self.assertIn('77,882',self.tg.sent[-1][1])
        b=self.store.db.execute('SELECT * FROM bills WHERE number=?',('TEST001',)).fetchone()
        bills.show_bill(self.tg,self.store,1,b,bot.money); self.assertIn('Sample Address',self.tg.sent[-1][1]); self.assertIn('43QX600G',self.tg.sent[-1][1])
        bills.original(self.tg,self.store,1,b['id']); self.assertEqual(self.tg.calls[-1][2]['document'][1],b'sample file '+bytes([1]))
        self.assertIn('Duplicate',bills.commit(self.store,self.draft(),bot.CATALOG,'new',103))
        self.assertEqual(self.store.summary('2026-12')['qty'],2)
        # Owner-only gate for searches and original retrieval.
        self.tg.calls.clear(); self.tg.sent.clear()
        bot.handle(self.tg,self.store,1,{'update_id':200,'message':{'from':{'id':2},'chat':{'id':2,'type':'private'},'text':'9876543210'}})
        bot.handle(self.tg,self.store,1,{'update_id':201,'callback_query':{'from':{'id':2},'message':{'chat':{'id':2,'type':'private'}},'data':f'original:{b["id"]}'}})
        self.assertFalse(self.tg.calls or self.tg.sent)
    def test_migration(self):
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)/'db.sqlite'; conn=sqlite3.connect(p)
            conn.executescript("CREATE TABLE bills(id INTEGER PRIMARY KEY, number TEXT UNIQUE NOT NULL, name TEXT NOT NULL, date TEXT NOT NULL, address TEXT NOT NULL); INSERT INTO bills VALUES(1,'OLD','Customer','2026-11-01','Address');")
            conn.close(); store=bot.Store(p)
            self.assertEqual(store.db.execute('SELECT mobile FROM bills').fetchone()[0],'')
            bills.handle_message(self.tg,store,1,{'text':'/setmobile OLD +91 98765 43210'},bot.CATALOG,bot.match,bot.money)
            self.assertEqual(store.db.execute('SELECT mobile FROM bills').fetchone()[0],'9876543210')
            self.assertEqual(store.summary('2026-11')['qty'],0); store.db.close()
    def test_normalize_and_cancel(self):
        self.assertEqual(bills.normalize_mobile('+91 98765-43210'),'9876543210')
        self.assertEqual(bills.normalize_mobile('43QX600G'),'')
        self.assertEqual(bills.extract_mobile('Branch MOB:7339571666\nContact Number: 98765 43210',''),'9876543210')
        self.assertEqual(bills.extract_mobile('Branch MOB:7339571666',''),'')
        bills.stage(self.store,self.draft(),'original_bill.jpg','image/jpeg',b'test')
        bills.save(self.store,None)
        self.assertIsNone(bills.load(self.store)); self.assertEqual(self.store.db.execute('SELECT count(*) FROM bill_pending_file').fetchone()[0],0)
    def test_attach_existing_and_pdf(self):
        self.store.add(bot.BY_CODE['GL43U4D3FG'],1,date='2026-12-02T12:00:00+05:30')
        d=self.draft(); bills.stage(self.store,d,'original_bill.pdf','application/pdf',b'sample')
        self.assertIsNone(bills.commit(self.store,d,bot.CATALOG,'attach',200))
        self.assertEqual(self.store.summary('2026-12')['qty'],1)
        self.assertTrue(bot.pdf_report(self.store,'2026-12').startswith(b'%PDF'))

if __name__=='__main__': unittest.main()

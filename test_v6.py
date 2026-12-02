import io, os, unittest
from unittest.mock import patch
from PIL import Image
import bills, bot
from test_v4 import FakeTelegram
from test_v5 import FakeBackend
from cloud import CloudSync

class CompressionTests(unittest.TestCase):
    def test_small_unchanged(self):
        f=io.BytesIO(); Image.new('RGB',(800,1000),'white').save(f,'JPEG')
        data=f.getvalue(); self.assertEqual(bills.archive_photo(data),(data,'image/jpeg','.jpg'))
    def test_large_photo_and_cloud_retrieval(self):
        im=Image.frombytes('RGB',(1800,2400),os.urandom(1800*2400*3)); f=io.BytesIO(); im.save(f,'JPEG',quality=96); data=f.getvalue()
        self.assertGreater(len(data),500000)
        backend=FakeBackend(); store=bot.Store(':memory:'); sync=CloudSync(backend,store)
        tg=FakeTelegram(); tg.download=lambda *args:data
        draft=dict(name='Sample',date='2026-12-02',number='TEST6',address='Sample address',mobile='9876543210',codes=['GL43U4D3FG'],uncertain=[])
        with patch.object(bills,'extract',return_value='sample') as scan, patch.object(bills,'parse',return_value=draft):
            bills.handle_message(tg,store,1,{'photo':[{'file_id':'sample'}],'message_id':11},bot.CATALOG,bot.match,bot.money)
            scan.assert_called_once_with(data,False)
        saved=store.db.execute('SELECT * FROM bill_pending_file').fetchone()
        self.assertLessEqual(len(saved['data']),500000); self.assertEqual(saved['mime'],'image/webp')
        with Image.open(io.BytesIO(saved['data'])) as out: out.verify()
        self.assertIsNone(bills.commit(store,bills.load(store),bot.CATALOG,'new',44)); sync.flush()
        recovered=bot.Store(':memory:'); CloudSync(backend,recovered,require_existing=True)
        bills.original(tg,recovered,1,1); self.assertEqual(tg.calls[-1][2]['document'][1],saved['data'])
        self.assertEqual(recovered.summary('2026-12')['total'],38941)
    def test_rejected_photo_no_sale(self):
        store=bot.Store(':memory:'); tg=FakeTelegram(); tg.download=lambda *args:b'bad'
        with patch.object(bills,'extract',return_value='x'),patch.object(bills,'parse',return_value={}):
            bills.handle_message(tg,store,1,{'photo':[{'file_id':'x'}],'message_id':1},bot.CATALOG,bot.match,bot.money)
        self.assertIsNone(bills.load(store)); self.assertIn('500 KB',tg.sent[-1][1]); self.assertEqual(store.summary('2026-12')['qty'],0)
if __name__=='__main__': unittest.main()

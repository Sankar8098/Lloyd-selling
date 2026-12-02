import csv, io, json, logging, os, re, sqlite3, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import requests
import bills
from cloud import CloudSync, MongoBackend, DurableTelegram
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle

ROOT = Path(__file__).resolve().parent
IST = timezone(timedelta(hours=5, minutes=30))
CATEGORIES = ['TV', 'AC', 'Fridge', 'Washing Machine']
with (ROOT/'catalog.csv').open(newline='', encoding='utf-8') as f:
    CATALOG = [dict(r, new_price=int(r['new_price'])) for r in csv.DictReader(f)]
BY_CODE = {r['code']: r for r in CATALOG}

def now(): return datetime.now(IST)
def money(n):
    s = str(abs(int(n)))
    if len(s)>3:
        tail, s = s[-3:], s[:-3]
        chunks=[]
        while s: chunks.insert(0,s[-2:]); s=s[:-2]
        s=','.join(chunks+[tail])
    return ('-' if n<0 else '')+s

def match(text):
    key=text.strip().upper()
    if not re.fullmatch(r'[A-Z0-9]+',key): return []
    if key in BY_CODE: return [BY_CODE[key]]
    return [r for r in CATALOG if r['model']==key or (r['code'].startswith('GL') and r['code'][2:]==key) or (r['model'].startswith('GL') and r['model'][2:]==key)]

class Store:
    def __init__(self,path):
        if str(path) != ':memory:': Path(path).parent.mkdir(parents=True,exist_ok=True)
        self.db=sqlite3.connect(path)
        self.db.row_factory=sqlite3.Row
        self.init_schema()
    def init_schema(self):
        self.db.executescript('''CREATE TABLE IF NOT EXISTS sales(id INTEGER PRIMARY KEY, event INTEGER UNIQUE NOT NULL, date TEXT NOT NULL, category TEXT NOT NULL, code TEXT NOT NULL, model TEXT NOT NULL, price INTEGER NOT NULL, void INTEGER NOT NULL DEFAULT 0); CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY, value TEXT NOT NULL); CREATE TABLE IF NOT EXISTS choices(message_id INTEGER PRIMARY KEY, code TEXT NOT NULL);''')
        bills.init(self)
    def get(self,k,default=''):
        row=self.db.execute('SELECT value FROM state WHERE key=?',(k,)).fetchone(); return row[0] if row else default
    def set(self,k,v):
        with self.db: self.db.execute('INSERT INTO state VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(k,str(v)))
    def add(self,r,event,date=None,choice=None):
        with self.db:
            if choice is not None:
                cur=self.db.execute('INSERT OR IGNORE INTO choices VALUES (?,?)',(choice,r['code']))
                if not cur.rowcount: return False
            cur=self.db.execute('INSERT OR IGNORE INTO sales(event,date,category,code,model,price) VALUES(?,?,?,?,?,?)',(event,date or now().isoformat(),r['category'],r['code'],r['model'],r['new_price']))
            return bool(cur.rowcount)
    def undo(self,event):
        with self.db:
            key='undo:'+str(event)
            if self.get(key): return None
            row=self.db.execute('SELECT * FROM sales WHERE void=0 ORDER BY id DESC LIMIT 1').fetchone()
            if row: self.db.execute('UPDATE sales SET void=1 WHERE id=?',(row['id'],))
            self.db.execute('INSERT INTO state VALUES (?,?)',(key,'1'))
            return row
    def summary(self,prefix):
        return self.db.execute('SELECT count(*) AS qty,coalesce(sum(price),0) AS total FROM sales WHERE void=0 AND date LIKE ?',(prefix+'%',)).fetchone()
    def groups(self,prefix):
        return self.db.execute('SELECT category,code,model,price,count(*) AS qty,sum(price) AS total FROM sales WHERE void=0 AND date LIKE ? GROUP BY category,code,model,price ORDER BY category,model,code,price',(prefix+'%',)).fetchall()
    def categories(self,prefix):
        return self.db.execute('SELECT category,count(*) AS qty,sum(price) AS total FROM sales WHERE void=0 AND date LIKE ? GROUP BY category',(prefix+'%',)).fetchall()

def pdf_report(store,month):
    rows=store.groups(month); total=store.summary(month); buf=io.BytesIO()
    doc=SimpleDocTemplate(buf,pagesize=A4,rightMargin=32,leftMargin=32,topMargin=36,bottomMargin=36,title='Lloyd Monthly Sales - '+month)
    styles=getSampleStyleSheet(); styles['Title'].textColor=colors.HexColor('#143D59')
    story=[Paragraph('LLOYD | MONTHLY SALES REPORT',styles['Title']),Paragraph(datetime.strptime(month,'%Y-%m').strftime('%B %Y')+' | NEW price basis | IST',styles['Normal']),Spacer(1,14)]
    def table(data,widths):
        t=Table(data,colWidths=widths,repeatRows=1,hAlign='LEFT'); t.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,0),colors.HexColor('#143D59')),('TEXTCOLOR',(0,0),(-1,0),colors.white),('FONTNAME',(0,0),(-1,0),'Helvetica-Bold'),('FONTSIZE',(0,0),(-1,-1),9),('VALIGN',(0,0),(-1,-1),'MIDDLE'),('TOPPADDING',(0,0),(-1,-1),7),('BOTTOMPADDING',(0,0),(-1,-1),7),('ROWBACKGROUNDS',(0,1),(-1,-1),[colors.white,colors.HexColor('#EDF4F7')]),('ALIGN',(1,1),(-1,-1),'RIGHT'),('LINEBELOW',(0,-1),(-1,-1),0.6,colors.HexColor('#143D59'))])); return t
    cat={r['category']:r for r in store.categories(month)}
    data=[['Category','Units','Amount (INR)']]+[[c,str(cat[c]['qty']),money(cat[c]['total'])] if c in cat else [c,'0','0'] for c in CATEGORIES]+[['TOTAL',str(total['qty']),money(total['total'])]]
    story += [table(data,[275,100,150]),Spacer(1,18),Paragraph('Model-wise breakdown',styles['Heading2'])]
    data=[['Category','Material code / model','Unit price','Qty','Total (INR)']]
    for r in rows:
        data.append([r['category'],Paragraph(r['code']+'<br/>'+r['model'],styles['Normal']),money(r['price']),str(r['qty']),money(r['total'])])
    if rows: story.append(table(data,[100,162,85,45,133]))
    else: story.append(Paragraph('No sales recorded for this month.',styles['Normal']))
    story += [Spacer(1,12),Paragraph('Recorded sales only. Each model entry counts as one unit; corrected entries are excluded. Prices are saved at the time of entry.',styles['Normal'])]
    def footer(canvas,doc):
        canvas.setFont('Helvetica',8); canvas.setFillColor(colors.HexColor('#536576')); canvas.drawString(32,20,'Lloyd Sales Tracker | '+month); canvas.drawRightString(A4[0]-32,20,'Page '+str(doc.page))
    doc.build(story,onFirstPage=footer,onLaterPages=footer); return buf.getvalue()

class Telegram:
    def __init__(self,token): self.url='https://api.telegram.org/bot'+token+'/'
    def call(self,method,params=None,files=None):
        for _ in range(4):
            r=requests.post(self.url+method, data=params if files else None, json=None if files else params, files=files,timeout=50)
            j=r.json()
            if j.get('ok'): return j['result']
            if j.get('error_code')==429: time.sleep(int(j.get('parameters',{}).get('retry_after',3))+1); continue
            raise RuntimeError('Telegram API error '+str(j.get('error_code',r.status_code)))
        raise RuntimeError('Telegram rate limit')
    def download(self,file_id,limit):
        info=self.call('getFile',{'file_id':file_id})
        url=self.url.replace('/bot','/file/bot',1)+info['file_path']
        data=bytearray()
        with requests.get(url,stream=True,timeout=40) as response:
            response.raise_for_status()
            for chunk in response.iter_content(65536):
                data.extend(chunk)
                if len(data)>limit: raise ValueError('File too large')
        return bytes(data)
    def send(self,chat,text,keyboard=None):
        p={'chat_id':chat,'text':text}
        if keyboard: p['reply_markup']=keyboard
        return self.call('sendMessage',p)
    def report(self,chat,store,month):
        return self.call('sendDocument',{'chat_id':chat,'caption':f'Monthly sales report - {month}'},{'document':(f'Lloyd_Sales_{month}.pdf',pdf_report(store,month),'application/pdf')})

MENU={'keyboard':[[{'text':'/today'},{'text':'/month'},{'text':'/pdf'}],[{'text':'/search'},{'text':'/undo'},{'text':'/help'}]],'resize_keyboard':True}
HELP='Send only one model number per sale. Example: 43QX600G. Send it again for another unit. No quantity needed.\n\n/backup - Private database backup (keep secure)\n/today - Today sales\n/month - Monthly sales\n/pdf - Current monthly PDF\n/pdf YYYY-MM - Past monthly PDF\n/undo - Undo last sale\n/help - Help\n\nSend bill photo/PDF for OCR. /bill - review draft; /billfind BILLNO - saved details; /billcancel - discard draft.\nSend customer mobile number or /search MOBILE to find saved bills. Tap a bill to see details and original file. /setmobile BILLNO MOBILE updates older bills. /billmobile MOBILE edits a draft.'

def summary_text(store,prefix,title):
    s=store.summary(prefix); cats={r['category']:r for r in store.categories(prefix)}
    return title+'\n\n'+'\n'.join(f'{c}: {cats[c]["qty"]} | ₹{money(cats[c]["total"])}' if c in cats else f'{c}: 0 | ₹0' for c in CATEGORIES)+f'\n\nTotal count: {s["qty"]}\nTotal: ₹{money(s["total"])}'

def record(tg,store,chat,row,event,choice=None):
    if not store.add(row,event,choice=choice): return
    d=now(); day=store.summary(d.strftime('%Y-%m-%d')); month=store.summary(d.strftime('%Y-%m'))
    tg.send(chat,f'✅ Sale added\n{row["category"]} | {row["model"]}\nCode: {row["code"]}\nNEW price: ₹{money(row["new_price"])}\nCount added: 1\n\nToday: {day["qty"]} | ₹{money(day["total"])}\nMonthly count: {month["qty"]}\nMonthly total: ₹{money(month["total"])}')

def handle(tg,store,owner,u):
    event=u['update_id']; m=u.get('message'); cb=u.get('callback_query')
    if cb:
        m=cb.get('message',{}); chat=m.get('chat',{}); uid=cb.get('from',{}).get('id')
        if uid!=owner or chat.get('type')!='private': return
        if bills.handle_callback(tg,store,chat['id'],cb,CATALOG,money,event): return
        code=cb.get('data','').removeprefix('sale:')
        tg.call('answerCallbackQuery',{'callback_query_id':cb['id']})
        if code in BY_CODE and cb.get('data','').startswith('sale:'):
            record(tg,store,chat['id'],BY_CODE[code],event,choice=m['message_id'])
            try: tg.call('editMessageReplyMarkup',{'chat_id':chat['id'],'message_id':m['message_id'],'reply_markup':{'inline_keyboard':[]}})
            except RuntimeError: pass
        return
    if not m or m.get('chat',{}).get('type')!='private' or m.get('from',{}).get('id')!=owner: return
    chat=m['chat']['id']; text=m.get('text','').strip(); d=now(); month=d.strftime('%Y-%m')
    if text=='/backup':
        import gzip
        data=gzip.compress(store.db.serialize(),compresslevel=5)
        if len(data)>45*1024*1024: tg.send(chat,'Backup exceeds Telegram upload limit. Export through the migration utility.'); return
        tg.call('sendDocument',{'chat_id':chat,'caption':'Private database backup. Contains customer data; keep secure.'},{'document':('lloyd_sales.db.gz',data,'application/gzip')}); return
    if bills.handle_message(tg,store,chat,m,CATALOG,match,money): return
    if text in ('/start','/help'): tg.send(chat,HELP,MENU)
    elif text=='/today': tg.send(chat,summary_text(store,d.strftime('%Y-%m-%d'),'Today | '+d.strftime('%d %b %Y')))
    elif text=='/month': tg.send(chat,summary_text(store,month,'Monthly sales | '+month))
    elif text=='/undo':
        r=store.undo(event); tg.send(chat,f'↩️ Removed: {r["model"]} | ₹{money(r["price"])}\n\n'+summary_text(store,month,'Monthly sales') if r else 'No sale to undo.')
    elif text=='/pdf' or text.startswith('/pdf '):
        selected=text[5:].strip() if text.startswith('/pdf ') else month
        try:
            if not re.fullmatch(r'\d{4}-\d{2}',selected): raise ValueError()
            datetime.strptime(selected,'%Y-%m')
        except ValueError: tg.send(chat,'Use /pdf or /pdf YYYY-MM'); return
        tg.report(chat,store,selected)
    else:
        rows=match(text)
        if not rows: tg.send(chat,'Model not found. Send one exact model or material code only. No quantity.'); return
        if len(rows)==1: record(tg,store,chat,rows[0],event)
        else:
            tg.send(chat,'Multiple variants found. Tap the exact material code to add one sale.',{'inline_keyboard':[[{'text':r['code']+' | ₹'+money(r['new_price']),'callback_data':'sale:'+r['code']}] for r in rows]})

def main():
    token=os.environ.get('BOT_TOKEN',''); owner=int(os.environ.get('OWNER_ID','0'))
    if not token or owner<=0: raise SystemExit('Set BOT_TOKEN and numeric OWNER_ID.')
    uri=os.environ.get('MONGODB_URI','')
    if not uri: raise SystemExit('Set MONGODB_URI; no local fallback in V6.')
    store=Store(':memory:')
    try:
        backend=MongoBackend(uri,os.environ.get('MONGODB_DB','lloyd_sales'),os.environ.get('MONGODB_NAMESPACE',str(owner)))
        sync=CloudSync(backend,store,os.environ.get('IMPORT_SQLITE_PATH'),os.environ.get('REQUIRE_EXISTING','0')=='1')
    except Exception as e: raise SystemExit('Cloud startup failed ('+type(e).__name__+'); check MongoDB configuration and migration.') from None
    tg=DurableTelegram(Telegram(token),sync)
    offset=int(store.get('offset','0')); logging.info('Sales tracker started')
    while True:
        try:
            d=now(); prev=(d.replace(day=1)-timedelta(days=1)).strftime('%Y-%m')
            if os.environ.get('AUTO_PDF','1')=='1' and d.hour>=9 and store.get('auto_pdf')!=prev:
                if store.summary(prev)['qty']>0: tg.report(owner,store,prev)
                store.set('auto_pdf',prev)
            updates=tg.call('getUpdates',{'offset':offset,'timeout':25,'allowed_updates':['message','callback_query']})
            for u in updates:
                handle(tg,store,owner,u); offset=u['update_id']+1; store.set('offset',offset); sync.safe_flush()
        except (requests.RequestException,RuntimeError,ValueError) as e:
            logging.warning('Temporary bot error (%s); retrying',type(e).__name__); time.sleep(5)

if __name__=='__main__':
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s'); main()

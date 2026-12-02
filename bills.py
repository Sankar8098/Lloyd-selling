"""Local invoice OCR and owner-confirmed sales. No cloud OCR service."""
import io, json, re, subprocess, tempfile
from datetime import datetime
from pathlib import Path
from collections import Counter
from PIL import Image, ImageOps, ImageFilter

MAX_BYTES = 10 * 1024 * 1024
MAX_PAGES = 5
MAX_PHOTO_BYTES = 500_000  # decimal KB; strict per newly uploaded photo

def archive_photo(data):
    """OCR uses the incoming image; archive a readable, bounded-size copy."""
    with Image.open(io.BytesIO(data)) as source:
        if source.width * source.height > 40_000_000: raise ValueError("Image too large")
        fmt=source.format
        if fmt not in ("JPEG", "PNG", "WEBP"): raise ValueError("Unsupported photo format")
        source.load()
        if len(data) <= MAX_PHOTO_BYTES:
            mime,suffix={"JPEG":("image/jpeg",".jpg"),"PNG":("image/png",".png"),"WEBP":("image/webp",".webp")}[fmt]
            return data,mime,suffix
        im=ImageOps.exif_transpose(source).convert("RGBA")
        bg=Image.new("RGB",im.size,"white"); bg.paste(im,mask=im.getchannel("A")); im=bg
        im.thumbnail((3600,3600),Image.Resampling.LANCZOS)
        while True:
            for quality in (92,85,78,70,60):
                buf=io.BytesIO(); im.save(buf,format="WEBP",quality=quality,method=4)
                if buf.tell() <= MAX_PHOTO_BYTES: return buf.getvalue(),"image/webp",".webp"
            if max(im.size)<=1200: break
            factor=max(.8,1200/max(im.size))
            im=im.resize(tuple(max(1,round(v*factor)) for v in im.size),Image.Resampling.LANCZOS)
    raise ValueError("Cannot archive within 500 KB at acceptable size; send a clearer bill photo")

FIELDS = ('name','date','number','address')

def init(store):
    store.db.executescript('''CREATE TABLE IF NOT EXISTS bills(id INTEGER PRIMARY KEY, number TEXT NOT NULL UNIQUE, name TEXT NOT NULL, date TEXT NOT NULL, address TEXT NOT NULL); CREATE TABLE IF NOT EXISTS bill_sales(sale_id INTEGER PRIMARY KEY REFERENCES sales(id), bill_id INTEGER NOT NULL REFERENCES bills(id));''')

    # Additive migration: preserve every existing sale and invoice.
    columns={r[1] for r in store.db.execute('PRAGMA table_info(bills)')}
    with store.db:
        if 'mobile' not in columns: store.db.execute("ALTER TABLE bills ADD COLUMN mobile TEXT NOT NULL DEFAULT ''")
        store.db.execute('CREATE INDEX IF NOT EXISTS bills_mobile ON bills(mobile,date)')
        store.db.execute('CREATE TABLE IF NOT EXISTS bill_files(bill_id INTEGER PRIMARY KEY REFERENCES bills(id), filename TEXT NOT NULL, mime TEXT NOT NULL, data BLOB NOT NULL)')
        store.db.execute('CREATE TABLE IF NOT EXISTS bill_pending_file(id INTEGER PRIMARY KEY CHECK(id=1), filename TEXT NOT NULL, mime TEXT NOT NULL, data BLOB NOT NULL)')

def normalize_mobile(value):
    value=value.strip()
    if not re.fullmatch(r'\+?[0-9 ()-]+',value): return ''
    digits=re.sub(r'\D','',value)
    if len(digits)==12 and digits.startswith('91'): digits=digits[2:]
    if len(digits)==11 and digits.startswith('0'): digits=digits[1:]
    return digits if re.fullmatch(r'[6-9]\d{9}',digits) else ''

def extract_mobile(header,full):
    # Only labelled customer contact fields; never use branch/footer helpline.
    for source in (header,full):
        for m in re.finditer(r'(?i)\b(?:customer\s+(?:mobile|phone|contact)|contact\s*(?:number|no\.?)|mobile(?:\s*(?:number|no\.?))?|phone(?:\s*(?:number|no\.?))?)\s*[:.-]*[ \t]*((?:\+?91[ \t-]*)?[6-9](?:[ \t-]*\d){9})(?![ \t-]*\d)',source):
            mobile=normalize_mobile(m.group(1))
            if mobile: return mobile
    return ''

def run(args):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60).stdout.decode('utf-8','replace')

def scan_image(path):
    with Image.open(path) as source:
        if source.width * source.height > 40_000_000: raise ValueError('Image too large')
        im=ImageOps.exif_transpose(source).convert('RGB'); im.thumbnail((2800,2800))
    target=path.parent/'ocr.png'; im.save(target)
    try:
        osd=run(['tesseract',str(target),'stdout','-l','osd','--psm','0'])
        preferred=-int(re.search(r'Rotate:\s*(\d+)',osd).group(1))%360
    except (subprocess.SubprocessError,AttributeError,ValueError):
        preferred=90 if im.height>im.width else 0
    def read(image, enhance=False):
        if enhance:
            image=image.convert('L')
            factor=min(2.5,3200/max(image.size))
            if factor>1: image=image.resize(tuple(round(v*factor) for v in image.size),Image.Resampling.LANCZOS)
            image=ImageOps.autocontrast(image).filter(ImageFilter.UnsharpMask(radius=1.5,percent=140,threshold=3))
        image.save(target)
        return run(['tesseract',str(target),'stdout','-l','eng','--psm','6'])
    def score(raw):
        return sum(bool(re.search(pattern,raw,re.I)) for pattern in (r'customer\s*name',r'bill(?:ing|ng)\s*address',r'contact\s*number',r'date\s*[:.]?\s*\d',r'b[i1l][lt1i]{1,3}\s*n?o\s*[:.]?',r'lloyd',r'hsn\s*code',r'vasanth'))
    best=None
    for angle in dict.fromkeys((preferred,90,270,0,180)):
        rotated=im.rotate(angle,expand=True)
        raw=read(rotated,enhance=max(rotated.size)<1500)
        n=score(raw)
        if best is None or n>best[0]: best=(n,rotated,raw)
        if n>=4: break
    _, im, raw=best
    if im.width>im.height:
        w,h=im.size
        # Wider header crop excludes most QR/background; don't require exact OCR labels first.
        header=read(im.crop((round(w*.06),round(h*.18),round(w*.67),round(h*.39))),True)
        if re.search(r'customer\s*name',header,re.I) and re.search(r'bill(?:ing|ng)\s*address',header,re.I):
            # Keep the full product table (no fixed height or duplicate rows).
            # Use the enhanced header only if it contains at least as many core fields.
            if score(header)>=3:
                return header+'\n__ITEMS_AND_FULL_OCR__\n'+raw
    return raw

def extract(data, pdf):
    if len(data)>MAX_BYTES: raise ValueError('File too large')
    with tempfile.TemporaryDirectory() as d:
        path=Path(d)/('bill.pdf' if pdf else 'bill.img'); path.write_bytes(data)
        if not pdf: return scan_image(path)
        info=run(['pdfinfo',str(path)])
        pages=int(re.search(r'^Pages:\s+(\d+)',info,re.M).group(1))
        if pages>MAX_PAGES: raise ValueError('PDF exceeds five pages')
        parts=[]
        for page in range(1,pages+1):
            raw=run(['pdftotext','-f',str(page),'-l',str(page),'-layout',str(path),'-'])
            # OCR pages lacking usable embedded text, including scanned invoices.
            if len(re.sub(r'\s','',raw))<80:
                base=Path(d)/f'page{page}'
                run(['pdftoppm','-f',str(page),'-l',str(page),'-r','200','-scale-to','2500','-singlefile','-png',str(path),str(base)])
                raw=scan_image(base.with_suffix('.png'))
            parts.append(raw)
        return '\n'.join(parts)

def date_value(value):
    for fmt in ('%Y-%m-%d','%d-%m-%Y','%d/%m/%Y','%d.%m.%Y','%d-%m-%y','%d/%m/%y','%d %b %Y','%d-%b-%Y','%d %B %Y'):
        try: return datetime.strptime(value.strip(),fmt).date().isoformat()
        except ValueError: pass
    return ''

def parse(text, catalog):
    header, _, full = text.partition('\n__ITEMS_AND_FULL_OCR__\n')
    full=full or text
    def field(pattern):
        m=re.search(r'(?im)(?:^|\b)(?:'+pattern+r')\s*[:#.-]?\s*([^\n]+)',header)
        return m.group(1).strip() if m else ''
    name=field(r'customer\s*name|buyer\s*name|party\s*name|sold\s*to|bill\s*to|name\s*:|வாடிக்கையாளர்\s*பெயர்')
    name=re.split(r'\s{2,}|\b(?:GSTIN|Phone|Mobile|(?:Contact|Gontace|Contace|Gontact)(?:\s*Number)?|Invoice No|Bill No)\b',name,1,flags=re.I)[0].strip(' :')
    name=re.sub(r'^(Mrs|Mr|Ms)\s*\.+\s*',r'\1. ',name,flags=re.I)
    number=field(r'(?:tax\s+)?(?:invoice|bill)\s*(?:no\.?|number|#)|b[i1l][lt1i]{1,3}\s*n?o\.?|ரசீது\s*எண்')
    if not re.search(r'\d',number):
        m=re.search(r'(?i)\bdate\s*[:.]?\s*\d{1,2}[/.-]\d{1,2}[/.-]\d{4}[^\n]*?\b(\d{10,18})\b',header)
        if m: number=m.group(1)
    # Numeric invoice numbers may be split by OCR whitespace. Do not infer digits.
    m=re.match(r'([0-9]+(?: +[0-9]+)*)\b',number)
    if m and len(re.sub(r'\s','',m.group(1)))>=6: number=re.sub(r'\s','',m.group(1))
    else:
        m=re.match(r'([A-Za-z0-9][A-Za-z0-9/_.-]{0,79})',number); number=m.group(1) if m else ''
    ds=field(r'(?:invoice\s+|bill\s+)?date|தேதி')
    m=re.search(r'\b(?:\d{1,4}[-/.]\d{1,2}[-/.]\d{2,4}|\d{1,2}[- ](?:[A-Za-z]{3,9})[- ]\d{4})\b',ds)
    date=date_value(m.group(0)) if m else ''
    address=''; address_mobile=''
    m=re.search(r'(?im)\b(?:customer\s+address|billing\s+address|address|முகவரி)\s*[:.-]*\s*([^\n]*)',header)
    if m:
        parts=[m.group(1).strip()]; lines=header[m.end():].splitlines()
        for line in lines[:6]:
            line=line.strip()
            if not line: continue
            if re.search(r'(?i)\b(?:contact\s+number|mobile|phone|gstin|invoice|bill\s*no|date|model|description|qty|total|serial|s\.?l?\s*no|amount|payment)\b',line): break
            if len(re.sub(r'[^A-Za-z0-9]','',line))<6: break
            parts.append(line)
            if re.search(r'(?<!\d)[6-9]\d{9}(?!\d)',line): break
        address=' '.join(parts)
        # Some printed bills repeat the customer's contact at the end of the billing address.
        phones=re.findall(r'(?<!\d)[6-9]\d{9}(?!\d)',address)
        if len(set(phones))==1: address_mobile=phones[0]
        address=re.sub(r'^[^A-Za-z0-9]+','',address)
        address=re.sub(r'\s+[=|]+\s+',' ',address)
        address=re.sub(r'(?i)\bTA\s+MIL\b','TAMIL',address)
        address=re.sub(r'(?i)\bTAMIL\s+NA\s*[:.,]*\s+DU\b','TAMIL NADU',address)
        address=re.sub(r'(?<!\d)[6-9]\d{9}(?!\d)','',address).strip(' ,:.-')[:500]
    # Only repair common OCR glyph substitutions on an explicitly Lloyd product row.
    # Never infer ambiguous models; all matches remain subject to owner review.
    glyphs=str.maketrans({'Q':'0','O':'0','G':'6','I':'1','L':'1','S':'5','B':'8','Z':'2'})
    canon=lambda v:v.translate(glyphs)
    aliases={v for r in catalog for v in (r['model'],r['code'])}
    corrected=[]
    def repair(line):
        if not re.search(r'\bLLOYD\b',line,re.I): return line
        def fix(m):
            token=m.group().upper()
            if token in aliases or len(token)<7 or not re.search(r'[A-Z]',token) or not re.search(r'\d',token): return m.group()
            matches=[v for v in aliases if canon(v)==canon(token)]
            if len(matches)==1:
                corrected.append(token+' → '+matches[0]); return matches[0]
            return m.group()
        return re.sub(r'[A-Za-z0-9]+',fix,line)
    text='\n'.join(repair(line) for line in full.splitlines())
    # Exact catalog tokens only. Ambiguous short aliases are not silently priced.
    tokens=set(re.findall(r'[A-Z0-9]+',text.upper())); codes=[]; uncertain=[]
    for r in catalog:
        if r['code'] in tokens: codes.append(r['code'])
    for model in sorted({r['model'] for r in catalog} & tokens):
        variants=[r['code'] for r in catalog if r['model']==model]
        if any(c in codes for c in variants): continue
        if len(variants)==1: codes.append(variants[0])
        else: uncertain.append(model+': '+', '.join(variants))
    codes=list(dict.fromkeys(codes))
    if re.search(r'(?i)description\s+of\s+goods|hsn\s*code',text):
        expanded=[]
        for code in codes:
            r=next(r for r in catalog if r['code']==code)
            hits=[]
            for line in text.splitlines():
                if not re.search(r'(?<![A-Z0-9])(?:'+re.escape(code)+'|'+re.escape(r['model'])+r')(?![A-Z0-9])',line.upper()): continue
                # Model is followed by HSN (six/eight digits), then quantity.
                q=re.search(r'\b\d{6,8}\s+(\d{1,2})\s+\d',line)
                if q and 1<=int(q.group(1))<=50: hits.append(int(q.group(1)))
            expanded.extend([code]*sum(hits or [1]))
        codes=expanded
    return dict(name=name[:200],date=date,number=number,address=address,mobile=extract_mobile(header,full) or address_mobile,codes=codes,uncertain=uncertain,corrected=corrected,reviewed=False)

def load(store):
    return json.loads(store.get('bill_draft','null'))

def save(store,d):
    with store.db:
        store.db.execute("INSERT INTO state VALUES ('bill_draft',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(json.dumps(d,ensure_ascii=False),))
        if d is None: store.db.execute('DELETE FROM bill_pending_file')

def stage(store,d,filename,mime,data):
    with store.db:
        store.db.execute("INSERT INTO state VALUES ('bill_draft',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(json.dumps(d,ensure_ascii=False),))
        store.db.execute('INSERT OR REPLACE INTO bill_pending_file VALUES (1,?,?,?)',(filename,mime,data))

def show_bill(tg,store,chat,b,money):
    rows=store.db.execute('SELECT s.* FROM sales s JOIN bill_sales bs ON s.id=bs.sale_id WHERE bs.bill_id=?',(b['id'],)).fetchall()
    lines=[f'🧾 Bill: {b["number"]}',f'Customer: {b["name"]}',f'Mobile: {b["mobile"] or "Not recorded"}',f'Date: {b["date"]}',f'Address: {b["address"]}','','Products:']
    for (model,price,void),qty in Counter((r['model'],r['price'],r['void']) for r in rows).items():
        lines.append(f'{model} × {qty} | ₹{money(price*qty)}'+(' (void)' if void else ''))
    active=[r for r in rows if not r['void']]
    lines.append(f'\nActive units: {len(active)} | NEW total: ₹{money(sum(r["price"] for r in active))}')
    has=store.db.execute('SELECT 1 FROM bill_files WHERE bill_id=?',(b['id'],)).fetchone()
    keyboard={'inline_keyboard':[[{'text':'📎 View saved bill','callback_data':f'original:{b["id"]}'}]]} if has else None
    if not has: lines.append('Original file not archived (older bill).')
    tg.send(chat,'\n'.join(lines)[:3900],keyboard)

def original(tg,store,chat,bill_id):
    f=store.db.execute('SELECT filename,mime,data FROM bill_files WHERE bill_id=?',(bill_id,)).fetchone()
    if not f: tg.send(chat,'Original bill is not archived.'); return
    tg.call('sendDocument',{'chat_id':chat,'caption':'Saved bill (photo may be compressed)' },{'document':(f['filename'],f['data'],f['mime'])})

def history(tg,store,chat,mobile,money,page=0):
    count=store.db.execute('SELECT count(*) FROM bills WHERE mobile=?',(mobile,)).fetchone()[0]
    if not count: tg.send(chat,'No saved bills for this mobile number. Older bills may need /setmobile BILLNO MOBILE.'); return
    page=max(0,min(page,(count-1)//8))
    rows=store.db.execute('SELECT b.*, (SELECT count(*) FROM bill_sales bs JOIN sales s ON s.id=bs.sale_id WHERE bs.bill_id=b.id AND s.void=0) AS units, (SELECT coalesce(sum(s.price),0) FROM bill_sales bs JOIN sales s ON s.id=bs.sale_id WHERE bs.bill_id=b.id AND s.void=0) AS total FROM bills b WHERE mobile=? ORDER BY date DESC,id DESC LIMIT 8 OFFSET ?',(mobile,page*8)).fetchall()
    totals=store.db.execute('SELECT count(*),coalesce(sum(s.price),0) FROM bills b JOIN bill_sales bs ON bs.bill_id=b.id JOIN sales s ON s.id=bs.sale_id WHERE b.mobile=? AND s.void=0',(mobile,)).fetchone()
    lines=[f'👤 Customer search: {mobile}',f'Bills: {count} | Units: {totals[0]} | NEW total: ₹{money(totals[1])}',f'Page {page+1}/{(count+7)//8} — tap a bill for full details.']
    keys=[]
    for b in rows:
        lines.append(f'\n{b["date"]} | {b["number"]}\n{b["name"]} | {b["units"]} unit(s) | ₹{money(b["total"])}')
        keys.append([{'text':f'{b["date"]} | {b["number"]}'[:60],'callback_data':f'details:{b["id"]}'}])
    nav=[]
    if page: nav.append({'text':'Previous','callback_data':f'phone:{mobile}:{page-1}'})
    if (page+1)*8<count: nav.append({'text':'Next','callback_data':f'phone:{mobile}:{page+1}'})
    if nav: keys.append(nav)
    tg.send(chat,'\n'.join(lines),{'inline_keyboard':keys})


def preview(tg,chat,d,catalog,money):
    lookup={r['code']:r for r in catalog}; codes=d['codes']; counts=Counter(codes)
    lines=['🧾 Bill review',f'Customer: {d["name"] or "NOT FOUND"}',f'Date: {d["date"] or "NOT FOUND"}',f'Bill no: {d["number"] or "NOT FOUND"}',f'Address: {d["address"] or "NOT FOUND"}',f'Mobile: {d.get("mobile") or "NOT FOUND — optional; add before saving"}','','Detected products:']
    for c,n in counts.items():
        r=lookup[c]; lines.append(f'{r["model"]} ({c}) × {n} | ₹{money(r["new_price"]*n)}')
    if d.get('archive_bytes') is not None:
        lines.append(f'\nSaved file size: {d["archive_bytes"]/1000:.1f} KB'+(f' (uploaded: {d["upload_bytes"]/1000:.1f} KB)' if d.get('upload_bytes') else ''))
    if not codes: lines.append('NOT FOUND')
    if d['uncertain']: lines+=['Ambiguous models:']+d['uncertain']
    if d.get('corrected'): lines+=['OCR model correction — verify:']+d['corrected']
    if not codes or not all(d.get(f) for f in FIELDS): lines+=['Scan incomplete. Cancel and resend as an uncompressed File with the bill upright, or edit missing fields below.']
    lines += [f'Count: {len(codes)} | NEW price total: ₹{money(sum(lookup[c]["new_price"] for c in codes))}', '', 'Verify ALL details and quantities. OCR reads quantity when recognizable; otherwise assumes one unit per model. Use /billmodels to correct or repeat codes.','/billname NAME | /billdate DD-MM-YYYY | /billno NUMBER | /billaddress ADDRESS | /billmobile MOBILE (or none) | /billmodels CODE,CODE | /billcancel']
    tg.send(chat,'\n'.join(lines)[:3900],{'inline_keyboard':[[{'text':'Save as NEW sales','callback_data':'bill:new:'+d['key'] }],[{'text':'Attach to EXISTING sales','callback_data':'bill:attach:'+d['key']}],[{'text':'Cancel','callback_data':'bill:cancel:'+d['key']}]]})

def commit(store,d,catalog,mode,event):
    lookup={r['code']:r for r in catalog}
    if not all(d.get(f) for f in FIELDS) or not d['codes'] or len(d['codes'])>50 or d['uncertain']: return 'Complete missing fields and resolve models before saving.'
    number=d['number'].upper().strip()
    if store.db.execute('SELECT 1 FROM bills WHERE number=?',(number,)).fetchone(): return 'Duplicate bill number. No sale added. /billcancel to discard.'
    with store.db:
        selected=[]
        if mode=='attach':
            for c,n in Counter(d['codes']).items():
                found=store.db.execute('SELECT s.id FROM sales s LEFT JOIN bill_sales b ON b.sale_id=s.id WHERE s.void=0 AND b.sale_id IS NULL AND s.code=? AND substr(s.date,1,10)=? ORDER BY s.id DESC',(c,d['date'])).fetchall()
                # Do not guess which unbilled sale belongs to this customer.
                if len(found)!=n: return f'Cannot safely attach {c}: {len(found)} unbilled sales on that date; bill needs {n}. No changes. Check date/models.'
                selected.extend(r[0] for r in found)
        b=store.db.execute('INSERT INTO bills(number,name,date,address,mobile) VALUES(?,?,?,?,?)',(number,d['name'],d['date'],d['address'],normalize_mobile(d.get('mobile','')))).lastrowid
        if mode=='new':
            for i,c in enumerate(d['codes']):
                r=lookup[c]
                # Negative event IDs reserved for invoice line entries.
                sid=store.db.execute('INSERT INTO sales(event,date,category,code,model,price) VALUES(?,?,?,?,?,?)',(-(event*100+i+1),d['date']+'T12:00:00+05:30',r['category'],c,r['model'],r['new_price'])).lastrowid
                selected.append(sid)
        for sid in selected: store.db.execute('INSERT INTO bill_sales VALUES (?,?)',(sid,b))
        store.db.execute('INSERT INTO bill_files(bill_id,filename,mime,data) SELECT ?,filename,mime,data FROM bill_pending_file WHERE id=1',(b,))
        store.db.execute('DELETE FROM bill_pending_file')
        store.db.execute("INSERT INTO state VALUES ('bill_draft','null') ON CONFLICT(key) DO UPDATE SET value='null'")
    return None

def handle_message(tg,store,chat,m,catalog,match,money):
    text=m.get('text','').strip(); d=load(store); doc=m.get('document'); photos=m.get('photo')
        if photos or doc:
        if d: tg.send(chat,'A bill is already awaiting review. Save it or use /billcancel first.'); return True
        f=photos[-1] if photos else doc; mime=f.get('mime_type',''); pdf=mime=='application/pdf' or f.get('file_name','').lower().endswith('.pdf')
        if doc and not pdf and mime not in ('image/jpeg','image/png','image/webp'): tg.send(chat,'Send a bill photo, JPG, PNG or PDF.'); return True
        if f.get('file_size',0)>MAX_BYTES: tg.send(chat,'Max bill size: 10 MB.'); return True
        try:
            data=tg.download(f['file_id'],MAX_BYTES); d=parse(extract(data,pdf),catalog)
        except Exception:
            tg.send(chat,'Could not read this file. Try a clear photo or an unlocked PDF (max 5 pages, 10 MB).'); return True
        d['key']=str(m['message_id'])
        d['upload_bytes']=len(data)
        if pdf: mime,suffix='application/pdf','.pdf'
        else:
            try: data,mime,suffix=archive_photo(data)
            except Exception:
                tg.send(chat,'Photo could not be saved within 500 KB safely. Send a clearer JPG/PNG photo. No sale added.'); return True
        d['archive_bytes']=len(data)
        stage(store,d,'saved_bill'+suffix,mime,data); preview(tg,chat,d,catalog,money); return True
    if text.startswith('/setmobile '):
        args=text.split(maxsplit=2)
        mobile=normalize_mobile(args[2]) if len(args)==3 else ''
        if not mobile: tg.send(chat,'Use /setmobile BILLNO MOBILE (10 digits).'); return True
        with store.db: cur=store.db.execute('UPDATE bills SET mobile=? WHERE number=?',(mobile,args[1].upper()))
        tg.send(chat,'Mobile updated. No sale added.' if cur.rowcount else 'Bill not found.'); return True
    if text.startswith('/search ') or text.startswith('/customer ') or normalize_mobile(text):
        mobile=normalize_mobile(text.split(maxsplit=1)[1] if text.startswith(('/search ','/customer ')) else text)
        if mobile: history(tg,store,chat,mobile,money)
        else: tg.send(chat,'Enter a valid 10-digit Indian mobile number.')
        return True
    if text in ('/search','/customer'):
        tg.send(chat,'Send a 10-digit mobile number, or /search MOBILE.'); return True
    if text.startswith('/billfind '):
        number=text.split(maxsplit=1)[1].strip().upper(); b=store.db.execute('SELECT * FROM bills WHERE number=?',(number,)).fetchone()
        if not b: tg.send(chat,'Bill not found.'); return True
        show_bill(tg,store,chat,b,money); return True
    if text=='/billcancel': save(store,None); tg.send(chat,'Bill draft discarded.'); return True
    if text=='/bill':
        if d: preview(tg,chat,d,catalog,money)
        else: tg.send(chat,'Send a bill photo or PDF. Use /billfind BILLNO to view a saved bill.')
        return True
    edits={'/billname':'name','/billdate':'date','/billno':'number','/billaddress':'address','/billmodels':'codes','/billmobile':'mobile'}
    cmd,_,value=text.partition(' ')
    if cmd not in edits: return False
    if not d: tg.send(chat,'No pending bill. Send a bill first.'); return True
    value=value.strip(); field=edits[cmd]
    if not value: tg.send(chat,'Provide a value after '+cmd); return True
    if field=='date':
        value=date_value(value)
        if not value: tg.send(chat,'Use DD-MM-YYYY.'); return True
    elif field=='number':
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9/_.-]{0,79}',value): tg.send(chat,'Use a valid invoice number (letters, digits, /, -, . or _).'); return True
    elif field=='mobile':
        if value.lower()=='none': value=''
        else:
            value=normalize_mobile(value)
            if not value: tg.send(chat,'Enter a valid 10-digit mobile number or none.'); return True
    elif field=='codes':
        codes=[]
        for token in value.split(','):
            found=match(token.strip())
            if len(found)!=1: tg.send(chat,'Unrecognized or ambiguous model: '+token[:60]+'. Use exact material code.'); return True
            codes.append(found[0]['code'])
        if len(codes)>50: tg.send(chat,'Maximum 50 units per bill.'); return True
        value=codes; d['uncertain']=[]
    elif len(value)> (500 if field=='address' else 200): tg.send(chat,'Value too long.'); return True
    d[field]=value; d['key']=str(m['message_id']); save(store,d); preview(tg,chat,d,catalog,money); return True

def handle_callback(tg,store,chat,cb,catalog,money,event):
    data=cb.get('data','')
    if re.fullmatch(r'(?:details|original):\d+',data):
        tg.call('answerCallbackQuery',{'callback_query_id':cb['id']})
        action,bid=data.split(':'); bid=int(bid)
        if action=='original': original(tg,store,chat,bid)
        else:
            b=store.db.execute('SELECT * FROM bills WHERE id=?',(bid,)).fetchone()
            if b: show_bill(tg,store,chat,b,money)
            else: tg.send(chat,'Bill not found.')
        return True
    if re.fullmatch(r'phone:[6-9]\d{9}:\d+',data):
        tg.call('answerCallbackQuery',{'callback_query_id':cb['id']})
        _,mobile,page=data.split(':'); history(tg,store,chat,mobile,money,int(page)); return True
    if not data.startswith('bill:'): return False
    tg.call('answerCallbackQuery',{'callback_query_id':cb['id']})
    d=load(store); parts=data.split(':'); mode=parts[1]
    if len(parts)!=3 or not d or d['key']!=parts[2]: tg.send(chat,'This bill preview has expired.'); return True
    if mode=='cancel': save(store,None); tg.send(chat,'Bill draft discarded.'); return True
    if mode not in ('new','attach'): return True
    error=commit(store,d,catalog,mode,event)
    if error: tg.send(chat,error); return True
    s=store.summary(d['date'][:7]); tg.send(chat,f'✅ Bill saved: {d["number"]}\nCustomer: {d["name"]}\nDate: {d["date"]}\n'+('New units added: '+str(len(d['codes'])) if mode=='new' else 'Attached to existing sales; no additional count.')+f'\nBill month count: {s["qty"]}\nBill month total: ₹{money(s["total"])}'); return True
                          

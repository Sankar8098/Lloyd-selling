"""MongoDB durable SQLite snapshots; one active bot instance only.
Content-addressed chunks keep photo data outside the manifest BSON size limit.
A revision CAS publishes the complete snapshot only after all chunks are durable.
"""
import gzip, hashlib, logging, os, sqlite3
from pathlib import Path

CHUNK=256*1024
MAX_DB=180*1024*1024  # keeps memory and Atlas free-tier staging bounded

def digest(data): return hashlib.sha256(data).hexdigest()

class MongoBackend:
    def __init__(self, uri, database, namespace):
        from pymongo import MongoClient
        from pymongo.write_concern import WriteConcern
        self.client=MongoClient(uri,serverSelectionTimeoutMS=12000,connectTimeoutMS=12000,socketTimeoutMS=30000)
        self.client.admin.command('ping')
        db=self.client.get_database(database,write_concern=WriteConcern(w='majority'))
        self.head=db['tracker_heads']; self.chunks=db['tracker_chunks']; self.ns=namespace
    def manifest(self): return self.head.find_one({'_id':self.ns})
    def read(self,key):
        doc=self.chunks.find_one({'_id':self.ns+':'+key})
        if not doc: raise RuntimeError('Missing cloud chunk')
        return bytes(doc['data'])
    def put(self,key,data):
        self.chunks.update_one({'_id':self.ns+':'+key},{'$setOnInsert':{'data':data}},upsert=True)
    def publish(self,old,new):
        if old is None: self.head.insert_one(dict(new,_id=self.ns))
        elif self.head.update_one({'_id':self.ns,'rev':old['rev']},{'$set':new}).matched_count!=1:
            raise RuntimeError('Cloud revision conflict; stop other bot instance')
    def remove(self,keys):
        for key in keys: self.chunks.delete_one({'_id':self.ns+':'+key})

class CloudSync:
    def __init__(self,backend,store,import_path=None,require_existing=False):
        self.backend=backend; self.store=store; self.current=backend.manifest()
        if self.current is not None:
            data=bytearray()
            for key in self.current['chunks']:
                part=backend.read(key)
                if digest(part)!=key: raise RuntimeError('Cloud chunk checksum failed')
                data.extend(part)
                if len(data)>MAX_DB: raise RuntimeError('Cloud database exceeds configured limit')
            if len(data)!=self.current['size'] or digest(data)!=self.current['sha256']: raise RuntimeError('Cloud database checksum failed')
            store.db.deserialize(bytes(data))
        elif require_existing:
            raise RuntimeError('Expected cloud database missing; check database and namespace')
        elif import_path:
            p=Path(import_path).resolve()
            if not p.is_file(): raise RuntimeError('Import database missing')
            with sqlite3.connect(p.as_uri()+'?mode=ro',uri=True) as source:
                if not source.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sales'").fetchone(): raise RuntimeError('Not a tracker database')
                source.backup(store.db)
        # Add any schema changes after restore or import.
        store.init_schema()
        if store.db.execute('PRAGMA quick_check').fetchone()[0]!='ok': raise RuntimeError('Invalid database')
        self.flush()
    def flush(self):
        data=self.store.db.serialize()
        if len(data)>MAX_DB: raise RuntimeError('Cloud database size limit reached; export backup and upgrade storage')
        sha=digest(data); old=self.current
        if old and sha==old['sha256']: return
        keys=[]; known=set(old['chunks']) if old else set()
        for i in range(0,len(data),CHUNK):
            part=data[i:i+CHUNK]; key=digest(part); keys.append(key)
            if key not in known: self.backend.put(key,part); known.add(key)
        new={'rev':(old['rev']+1 if old else 1),'sha256':sha,'size':len(data),'chunks':keys}
        self.backend.publish(old,new); self.current=new
        # Cleanup only after publication. A failed cleanup never invalidates the new head.
        if old:
            try: self.backend.remove(set(old['chunks'])-set(keys))
            except Exception: logging.warning('Cloud old-chunk cleanup failed; check Atlas storage')
    def safe_flush(self):
        try: self.flush()
        except Exception as e:
            # No credentials or customer data in logs. Do not acknowledge unpersisted sales.
            raise SystemExit('Cloud save failed ('+type(e).__name__+'); stopped to protect data. Check Atlas and restart.') from None
    def backup(self): return gzip.compress(self.store.db.serialize(),compresslevel=5)

class DurableTelegram:
    """Persist before sending confirmations. Polling uses same guard."""
    def __init__(self,tg,sync): self.tg=tg; self.sync=sync
    def call(self,*args,**kwargs): self.sync.safe_flush(); return self.tg.call(*args,**kwargs)
    def send(self,*args,**kwargs): self.sync.safe_flush(); return self.tg.send(*args,**kwargs)
    def report(self,*args,**kwargs): self.sync.safe_flush(); return self.tg.report(*args,**kwargs)
    def download(self,*args,**kwargs): return self.tg.download(*args,**kwargs)

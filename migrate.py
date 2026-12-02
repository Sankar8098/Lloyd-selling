"""Offline owner migration/export. Stop every bot before running. Never overwrites an existing cloud DB."""
import argparse, gzip, os, tempfile
from pathlib import Path
from bot import Store
from cloud import MongoBackend,CloudSync

def main():
    p=argparse.ArgumentParser(); p.add_argument('action',choices=['import','export']); p.add_argument('path'); a=p.parse_args()
    backend=MongoBackend(os.environ['MONGODB_URI'],os.environ.get('MONGODB_DB','lloyd_sales'),os.environ.get('MONGODB_NAMESPACE',os.environ['OWNER_ID']))
    store=Store(':memory:'); path=Path(a.path)
    if a.action=='export':
        sync=CloudSync(backend,store,require_existing=True)
        data=store.db.serialize()
        with path.open('xb') as f: f.write(gzip.compress(data) if path.suffix=='.gz' else data)
    else:
        if backend.manifest() is not None: raise RuntimeError('Cloud database already exists; no overwrite allowed.')
        if path.suffix=='.gz':
            with tempfile.TemporaryDirectory() as temp:
                dest=Path(temp)/'restore.db'; dest.write_bytes(gzip.decompress(path.read_bytes())); CloudSync(backend,store,dest)
        else: CloudSync(backend,store,path)
    print('Completed. Keep backup private.')
if __name__=='__main__':
    try: main()
    except Exception as e: raise SystemExit('Migration/export failed ('+type(e).__name__+'). Check configuration, path, and existing database.') from None

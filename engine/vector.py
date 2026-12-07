"""Explicit opt-in bootstrap adapter; no generative provider calls."""
from engine.foundation import ROOT, read
def client():
    import chromadb
    cfg=read(ROOT/'knowledge/vector/config.json')
    if cfg['mode']=='embedded': return chromadb.PersistentClient(path=str(ROOT/cfg['path']))
    if cfg['mode']=='http': return chromadb.HttpClient(host=cfg['host'],port=cfg['port'])
    raise ValueError('Unsupported Chroma mode')
def collection(scope):
    import re
    if not re.fullmatch(r'[a-z][a-z0-9-]{0,62}',scope): raise ValueError('Invalid scope')
    return client().get_or_create_collection('project_'+scope)
def health(): return {'heartbeat':client().heartbeat()}
def index(scope, source_id, text):
    import hashlib
    if not source_id or not text: raise ValueError('Source and text required')
    collection(scope).upsert(ids=[source_id],documents=[text],metadatas=[{'source_hash':hashlib.sha256(text.encode()).hexdigest(),'scope':scope}])
def search(scope,text): return collection(scope).query(query_texts=[text],n_results=5)

"""Dedicated Adam collections, validated against current owner-selected sources."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import venv

from engine import vector
from engine.knowledge.retriever import retrieve
from engine.knowledge.indexer import Source
from engine.foundation import ROOT
from engine.runtime_paths import shared_state_root
from engine.retained_continuation import require

WEIGHTS="53aa51172d142c89d9012cce15ae4d6cc0ca6895895114379cacb4fab128d9db"
FILES=["1_Pooling/config.json","config.json","config_sentence_transformers.json","model.safetensors",
       "modules.json","sentence_bert_config.json","special_tokens_map.json","tokenizer.json",
       "tokenizer_config.json","vocab.txt"]
PACKAGES=["torch==2.8.0","sentence-transformers==5.1.2","transformers==4.57.3","huggingface-hub==0.36.0"]


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def paths():
    config=vector._read_embedding_config()
    model=Path(config["resolved_model_path"])
    require(model==ROOT/"runtime/vector/models/all-MiniLM-L6-v2" and model.resolve()==model
            and config["model_id"]=="sentence-transformers/all-MiniLM-L6-v2"
            and config["remote_fallback"] is False and config["dimension"]==384,"unexpected_embedding_config")
    private=shared_state_root(ROOT)/"adam-minilm-v1"
    require(private.resolve()==private,"linked_rag_environment")
    if private.exists():
        require(private.is_dir() and private.stat().st_uid==os.getuid() and not private.stat().st_mode&0o077,
                "private_rag_environment_required")
    return private,model


def worker(action,path,inputs,*,timeout=100):
    private,_=paths()
    python=private/"venv/bin/python"
    require(python.is_file(),"embedding_runtime_missing")
    env={"PATH":"/usr/bin:/bin","HOME":str(private),"HF_HOME":str(private/"cache"),
         "LANG":"en_US.UTF-8","PYTHONNOUSERSITE":"1"}
    proc=subprocess.run([str(python),"-I","-B",str(ROOT/"engine/adam_embeddings.py"),action,str(path)],
        env=env,cwd=private,input=json.dumps(inputs),text=True,timeout=900 if action=="download" else timeout,
        stdout=subprocess.PIPE,stderr=None if action=="download" else subprocess.PIPE)
    require(proc.returncode==0,"local_embedding_worker_failed")
    if action=="download":
        return
    rows=json.loads(proc.stdout)
    if action=="intent":
        return rows
    require(isinstance(rows,list) and len(rows)==len(inputs) and all(
        isinstance(v,list) and len(v)==384 and all(type(x) is float and math.isfinite(x) for x in v)
        and abs(sum(x*x for x in v)-1)<.01 for v in rows),"invalid_embedding")
    return rows


def fingerprint(path):
    require(path.is_dir() and not path.is_symlink() and not any(f.is_symlink() for f in path.rglob("*"))
            and {str(f.relative_to(path)) for f in path.rglob("*") if f.is_file()}==set(FILES),
            "unexpected_model_files")
    hashes={f:hashlib.sha256((path/f).read_bytes()).hexdigest() for f in FILES}
    require(hashes["model.safetensors"]==WEIGHTS,"model_checksum_mismatch")
    modules=[(v["type"],v["path"]) for v in json.loads((path/"modules.json").read_text())]
    allowed=[("sentence_transformers.models.Transformer",""),("sentence_transformers.models.Pooling","1_Pooling"),
             ("sentence_transformers.models.Normalize","2_Normalize")]
    require(modules in (allowed,allowed[:2]),"unexpected_model_modules")
    return sha(json.dumps(hashes,sort_keys=True))


def provision():
    require(sys.platform=="darwin" and os.uname().machine=="arm64" and sys.version_info[:2]==(3,12)
            and os.getuid()!=0,"apple_silicon_python312_required")
    import fcntl
    private,model=paths()
    private.mkdir(mode=0o700,parents=True,exist_ok=True)
    with open(private/"setup.lock","a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        target=private/"venv"
        marker=private/"ready.json"
        require(not target.is_symlink() and not marker.is_symlink(),"linked_rag_file")
        if not marker.exists() or not (target/"bin/python").exists() or subprocess.run(
                [str(target/"bin/python"),"-I","-c",
                 "import importlib.metadata as m; assert all(m.version(k)==v for k,v in " +
                 repr([x.split("==") for x in PACKAGES]) + ")"],timeout=30).returncode:
            print("Installing MiniLM in a separate environment…",flush=True)
            venv.EnvBuilder(with_pip=True,symlinks=True).create(target)
            pip=[str(target/"bin/python"),"-I","-m","pip","--isolated"]
            subprocess.run(pip+["install","--only-binary=:all:","--index-url","https://pypi.org/simple",*PACKAGES],
                           check=True,timeout=1800)
            subprocess.run(pip+["check"],check=True,timeout=90)
        if not model.exists():
            model.parent.mkdir(parents=True,exist_ok=True)
            with tempfile.TemporaryDirectory(dir=model.parent) as folder:
                staging=Path(folder)/"candidate"
                worker("download",staging,FILES)
                fingerprint(staging)
                worker("encode",staging,["offline model verification"])
                require(not model.exists(),"concurrent_model_install")
                staging.rename(model)
        evidence={"fingerprint":fingerprint(model),"packages":PACKAGES}
        if marker.exists():
            require(json.loads(marker.read_text())==evidence,"embedding_install_changed")
        worker("encode",model,["local readiness"])
        if not marker.exists():
            with marker.open("x") as f:
                json.dump(evidence,f)
    return check()


def client():
    conf=vector._read_config()
    require(conf.get("mode")=="http" and conf.get("host")=="127.0.0.1" and conf.get("port")==8000,
            "local_chroma_required")
    result=vector.client()
    require(result.heartbeat(),"chroma_unavailable")
    return result


def encoder():
    private,model=paths()
    fp=fingerprint(model)
    require(json.loads((private/"ready.json").read_text())=={"fingerprint":fp,"packages":PACKAGES},
            "model_not_provisioned")
    return fp,lambda texts:worker("encode",model,texts)


def check():
    fp,encode=encoder()
    values=encode(["repair a flat tyre","apple pie recipe","punctured car tire"])
    conn=client()
    name="adam_probe_"+secrets.token_hex(12)
    group=conn.create_collection(name=name,embedding_function=None)
    try:
        group.upsert(ids=["repair","food"],embeddings=values[:2],metadatas=[{"probe":"a"},{"probe":"b"}])
        result=group.query(query_embeddings=[values[2]],n_results=1,include=["metadatas"])
        require(result["ids"]==[["repair"]],"semantic_probe_failed")
    finally:
        conn.delete_collection(name)
    return dict(status="rag_ready",dimension=384,fingerprint=fp,chroma="loopback",
                semantic_probe="passed",provider_invocations=0)


def semantic(scope,sources,query,active):
    """One writer per workspace under the conversation lock. No document text stored in Chroma."""
    require(active(),"expired")
    fp,encode=encoder()
    from engine.conversation import THREAD
    namespace=scope if THREAD.get()=="main" else scope+"/"+THREAD.get()
    name="adam_v1_"+sha(namespace)[:32]
    meta={"model":fp,"workspace":sha(scope)}
    connection=client()
    require(active(),"expired")
    target=connection.get_or_create_collection(name=name,metadata=meta,embedding_function=None)
    require(target.metadata==meta and target.count()<=1000,"index_identity_changed")
    previous=target.get(include=["metadatas"])
    existing=dict(zip(previous["ids"],previous["metadatas"],strict=True))
    expected={s.source_id:dict(source_id=s.source_id,source_ref=s.source_ref,scope=scope,source_hash=sha(s.text))
              for s in sources}
    changed=[s for s in sources if existing.get(s.source_id)!=expected[s.source_id]]
    vectors=encode([s.text for s in changed]+[query])
    require(active(),"expired")
    for start in range(0,len(changed),64):
        batch=changed[start:start+64]
        ids=[s.source_id for s in batch]
        require(active(),"expired")
        target.upsert(ids=ids,embeddings=vectors[start:start+len(ids)],metadatas=[expected[k] for k in ids])
    stale=existing.keys()-expected.keys()
    if stale:
        require(active(),"expired")
        target.delete(ids=sorted(stale))
    actual=target.get(include=["metadatas"])
    require(dict(zip(actual["ids"],actual["metadatas"],strict=True))==expected,"index_verification_failed")
    if not sources:
        return {"ids":[[]],"metadatas":[[]]}
    require(active(),"expired")
    return target.query(query_embeddings=[vectors[-1]],n_results=min(len(sources),4),include=["metadatas"])


def lookup(scope,sources,text,permission,active):
    sources=[s for s in sources if s.scope==scope]
    context=vector.VectorAccessContext(scope)
    def backend(wid,query,*,access_context):
        require(wid==scope and access_context==context,"scope_changed")
        def authorised():
            from engine.permissions import PermissionDecision
            if not active():
                return False
            decision=permission("vector.read",{"resource":"vector_collection","scope":scope})
            return isinstance(decision,PermissionDecision) and decision.allowed and decision.reason_code=="allowed"
        return semantic(scope,sources,query,authorised)
    try:
        result=retrieve(scope,sources,access_context=context,source_id=text,query=text,limit=4,
            allow_semantic=True,semantic_permission_check=permission,semantic_backend=backend)
    except Exception:
        # Only repeat the deterministic read. Never retry a model call.
        result=retrieve(scope,sources,access_context=context,source_id=text,query=text,limit=4)
        result["degraded"]=True
    return result


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=["provision","check"])
    try:
        print(json.dumps(provision() if parser.parse_args().action=="provision" else check(),indent=2))
    except Exception as exc:
        print(json.dumps(dict(status="blocked",reason=str(exc) if type(exc) is ValueError else type(exc).__name__)))
        sys.exit(1)

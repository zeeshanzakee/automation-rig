"""Deterministic candidate package and release assessment, no deployment."""
import hashlib,io,zipfile,base64
from engine.commissioned_inputs import safe_relative,unique
from engine.release import build_candidate_manifest
from engine.publish_preflight import SECRET

def package(v):
    files=unique(v["files"],"path")
    if not files:raise ValueError("empty_package")
    buffer=io.BytesIO();entries=[]
    with zipfile.ZipFile(buffer,"w",compression=zipfile.ZIP_STORED) as z:
        for path,item in sorted(files.items()):
            if not safe_relative(path):raise ValueError("unsafe_path")
            data=item["text"].encode("utf-8") if "text" in item else base64.b64decode(item["base64"],validate=True)
            if len(data)>200000:raise ValueError("package_file_limit")
            if SECRET.search(data):raise ValueError("potential_secret")
            info=zipfile.ZipInfo(path,(1980,1,1,0,0,0));info.create_system=3;info.external_attr=0o100644<<16
            z.writestr(info,data);entries.append({"path":path,"sha256":hashlib.sha256(data).hexdigest()})
    raw=buffer.getvalue()
    return {"archive_base64":base64.b64encode(raw).decode(),"archive_sha256":hashlib.sha256(raw).hexdigest(),"entries":entries,"published":False}
def verify(v):
    raw=base64.b64decode(v["archive_base64"],validate=True)
    if hashlib.sha256(raw).hexdigest()!=v["expected_sha256"]:raise ValueError("archive_preimage")
    expected=unique(v["entries"],"path");observed={}
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            for entry in z.infolist():
                if not safe_relative(entry.filename) or entry.filename in observed or entry.compress_type!=zipfile.ZIP_STORED or entry.file_size>262144 or entry.is_dir() or entry.external_attr>>16!=0o100644:raise ValueError("unsafe_archive")
                data=z.read(entry)
                if SECRET.search(data):raise ValueError("potential_secret")
                observed[entry.filename]=hashlib.sha256(data).hexdigest()
    except (zipfile.BadZipFile,RuntimeError) as e:raise ValueError("invalid_archive") from e
    return {"match":observed=={k:r["sha256"] for k,r in expected.items()},"observed_entries":len(observed),"deployment_verified":False}
def prepare(v):
    return {"candidate":build_candidate_manifest(release_id=v["release_id"],source_fingerprint=v["source_fingerprint"],
              test_evidence_refs=v["test_refs"],migration_refs=v["migration_refs"],stable_baseline_fingerprint=v["baseline_fingerprint"],
              approval_requirements=["release_promotion"],gate_evidence_ref=v["gate_ref"]),"promotion_performed":False}
def rollback_plan(v):
    if v["candidate_fingerprint"]==v["baseline_fingerprint"]:raise ValueError("identical_state")
    return {"restore_fingerprint":v["baseline_fingerprint"],"from_fingerprint":v["candidate_fingerprint"],
            "steps":["confirm exact active candidate and baseline","obtain independent rollback approval","restore versioned baseline with approved adapter","verify health and exact state"],"rollback_performed":False}


def registered_preview_candidate(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'release.preview_candidate', ['release.prepare'], prepare)


def registered_package_supplied_files(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'release.package_supplied_files', ['release.prepare'], package)


def registered_verify_supplied_package(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'release.verify_supplied_package', ['release.prepare'], verify)


def registered_preview_rollback(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'release.preview_rollback', ['release.prepare'], rollback_plan)

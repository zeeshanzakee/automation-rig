"""Central-only retained CI observations. Import is explicit, not a grant or verdict."""
from __future__ import annotations
import argparse
from datetime import datetime,timezone
import json
import math
import os
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from engine.ci_regression import report
from engine.ci_parallel import verify_retained,digest
from engine.runtime_paths import shared_state_root
from engine.registry import ROOT
from engine.platform_support import is_link_or_reparse

def _json(path,limit=20_000_000):
    if not path.is_file() or is_link_or_reparse(path) or path.stat().st_size>limit:raise ValueError("observation_file_invalid")
    return json.loads(path.read_text(encoding="utf-8"))

def _num(v):
    return v if type(v) in (int,float) and math.isfinite(v) and v>=0 else None

def inspect(folder):
    folder=Path(folder).resolve(strict=True)
    proof=_json(folder/"ci-evidence.json")
    if proof.get("lane") not in {"macos-latest","ubuntu-latest"} or proof.get("mode") not in {"full","reused"}:raise ValueError("invalid_ci_evidence")
    if any(not isinstance(proof.get(k),str) or not re.fullmatch(r"[0-9a-f]{40,64}",proof[k]) for k in ("source_sha","tree_sha")):raise ValueError("invalid_source")
    if any(type(proof.get(k)) is not int or proof[k]<1 for k in ("run_id","run_attempt")):raise ValueError("invalid_run_identity")
    xml=folder/"regression.xml"
    if is_link_or_reparse(xml) or xml.stat().st_size>50_000_000:raise ValueError("invalid_report")
    checked=report(xml,1)
    if checked!=proof.get("report"):raise ValueError("report_digest_changed")
    perf=None
    if proof["mode"]=="full":
        work=folder/"parallel-evidence";plan=_json(work/"plan.json")
        verified=verify_retained(work,xml,commit=proof["source_sha"],tree=proof["tree_sha"],minimum=plan["minimum"])
        if verified!=proof.get("parallel"):raise ValueError("parallel_proof_changed")
        if proof.get("performance_sha256") or (work/"performance.json").exists():
            if digest(work/"performance.json")!=proof.get("performance_sha256"):raise ValueError("performance_digest_changed")
            p=_json(work/"performance.json")
            if p.get("source")!=plan["identity"] or p.get("report")!={"count":checked["count"],"sha256":checked["sha256"]} or p.get("status")!="strict_parallel_regression_passed" or p.get("workers")!=verified["workers"]:
                raise ValueError("performance_source_mismatch")
            samples=p.get("samples",[])
            if not isinstance(samples,list) or not samples or len(samples)>500:raise ValueError("performance_samples_invalid")
            mem=[_num(r.get("resources",{}).get("memory_available_bytes")) for r in samples]
            loads=[_num(r.get("resources",{}).get("load_average_1m")) for r in samples]
            perf={"workers":verified["workers"],"wall_seconds":_num(p.get("wall_seconds")),
                  "minimum_observed_available_memory_bytes":min((x for x in mem if x is not None),default=None),
                  "peak_observed_load_1m":max((x for x in loads if x is not None),default=None),"samples":len(samples)}
    else:
        inherited=proof.get("inherited_from",{})
        if inherited.get("report")!=checked or any(inherited.get(k)!=proof.get(k) for k in ("tree_sha","environment","lane","repository","parents")) or not proof.get("environment"):
            raise ValueError("inherited_identity_mismatch")
        if report(folder/"smoke.xml",1)!=proof.get("smoke"):raise ValueError("smoke_digest_changed")
    slow=[]
    for t in ET.parse(xml).getroot().iter("testcase"):
        duration=_num(float(t.get("time","0")))
        if duration is not None:slow.append({"test":(t.get("classname","")+"::"+t.get("name",""))[:300],"seconds":round(duration,3)})
    slow=sorted(slow,key=lambda r:(-r["seconds"],r["test"]))[:10]
    return {"id":f"{proof['run_id']}-{proof['run_attempt']}-{proof['lane']}","run_id":proof["run_id"],"attempt":proof["run_attempt"],"lane":proof["lane"],
            "event":proof.get("event"),"status":"retained_report_validated","mode":proof["mode"],"source_sha":proof["source_sha"],"tree_sha":proof["tree_sha"],
            "count":checked["count"],"report_sha256":checked["sha256"],"performance":perf,"slow_tests":slow,
            "basis":"local retained artifact integrity; remote status not polled; inherited timings historical"}

def folder_for(root):
    state=shared_state_root(root)
    folder=state/"ci-observations"
    if folder.exists() and (is_link_or_reparse(folder) or folder.resolve()!=folder):raise ValueError("observation_folder_aliased")
    return folder

def record(root,artifact):
    result=inspect(artifact);folder=folder_for(root);folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    p=folder/(result["id"]+".json")
    if p.exists():
        old=_json(p)
        if {k:v for k,v in old.items() if k!="recorded_at"}!=result:raise ValueError("observation_conflict")
        return old
    result["recorded_at"]=datetime.now(timezone.utc).isoformat()
    # Exclusive create: immutable observation, no overwrite by a later attempt.
    fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,"w",encoding="utf-8") as f:json.dump(result,f,indent=2)
    return result

def history(root):
    try:folder=folder_for(root)
    except (OSError,ValueError):return {"status":"unavailable","runs":[]}
    if not folder.is_dir():return {"status":"not_imported","runs":[]}
    rows=[]
    for p in sorted(folder.glob("*.json"),reverse=True)[:100]:
        try:
            if not re.fullmatch(r"\d+-\d+-(macos-latest|ubuntu-latest)\.json",p.name):continue
            row=_json(p,100_000)
            if row.get("id")+".json"!=p.name or row.get("status")!="retained_report_validated":continue
            rows.append({k:row.get(k) for k in ("id","run_id","attempt","lane","event","mode","source_sha","tree_sha","count","performance","slow_tests","basis","recorded_at","status")})
        except (OSError,ValueError,TypeError,KeyError):continue
    return {"status":"available" if rows else "not_imported","runs":rows,"basis":"retained local observations, not a live remote CI feed"}

def ingest(root,inbox):
    """Process unpacked local artifacts. One rejected lane never hides another."""
    if is_link_or_reparse(inbox) or inbox.absolute()!=inbox.resolve(strict=True) or not inbox.is_dir():
        raise ValueError("invalid_ci_inbox")
    folders=list(inbox.iterdir())
    if not 1<=len(folders)<=100:
        raise ValueError("ci_inbox_size")
    accepted=[]
    errors=[]
    for i,folder in enumerate(sorted(folders)):
        try:
            if (not folder.is_dir() or is_link_or_reparse(folder) or
                    is_link_or_reparse(folder/"parallel-evidence")):
                raise ValueError("invalid_artifact_directory")
            accepted.append(record(root,folder)["id"])
        except (OSError,ValueError,KeyError,TypeError,AttributeError,ET.ParseError) as exc:
            errors.append({"index":i,"error":type(exc).__name__})
    return {"status":"partial" if errors else "imported","accepted":accepted,"rejected":errors}


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("action",choices=["inspect","record","ingest"]);p.add_argument("artifact",type=Path)
    a=p.parse_args(argv)
    try:
        if a.action=="ingest":
            result=ingest(ROOT,a.artifact)
            print(json.dumps(result,indent=2))
            return 2 if result["rejected"] else 0
        r=inspect(a.artifact) if a.action=="inspect" else record(ROOT,a.artifact)
        print(json.dumps(r,indent=2));return 0
    except (OSError,ValueError,KeyError,TypeError,ET.ParseError) as exc:
        print(json.dumps({"status":"blocked","reason":type(exc).__name__}));return 2
if __name__=="__main__":raise SystemExit(main())

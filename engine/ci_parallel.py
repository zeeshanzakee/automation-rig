"""External CI regression: isolated source, state and pytest processes per shard.

Not a native candidate runner. No project, provider, or operating grants.
The whole collection is authoritative; each test must appear exactly once.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, wait
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

from engine.ci_regression import report as strict_report, MIN_FULL
from engine.regression import _passing_nodes
from engine.ci_resources import observe, choose_workers

def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def git(root,*args):
    return subprocess.check_output(["git","-C",str(root),*args],text=True,timeout=90).strip()

def json_write(path,value):
    path.write_text(json.dumps(value,sort_keys=True,indent=2)+"\n",encoding="utf-8")

def junit_identity(node):
    # Pytest's standard xunit2 module/class/name convention. Preserve
    # parameter IDs intact, including embedded colon/slash characters.
    address, bracket, params = node.partition("[")
    parts=address.split("::")
    if len(parts)<2 or not re.fullmatch(r"tests/[A-Za-z0-9_.\-/]+\.py",parts[0]) or ".." in Path(parts[0]).parts:
        raise ValueError("unsupported_collected_node")
    module=parts[0][:-3].replace("/",".")
    return ".".join([module,*parts[1:-1]])+"::"+parts[-1]+bracket+params

def make_plan(nodes,workers,weights=None):
    if type(workers) is not int or not 1<=workers<=5 or not isinstance(nodes,list) or not nodes:
        raise ValueError("invalid_worker_or_collection")
    groups=defaultdict(list); identities=set()
    for node in nodes:
        if not isinstance(node,str):raise ValueError("invalid_collected_node")
        identity=junit_identity(node)
        if identity in identities:raise ValueError("duplicate_collected_identity")
        identities.add(identity)
        groups[node.split("::",1)[0]].append(identity)
    if len(groups)<workers:raise ValueError("insufficient_distinct_modules")
    # Entire modules stay together (module/class fixtures). Longest estimated
    # group first; use previous measured module durations only when supplied.
    weights=weights or {}
    def weight(name):
        v=weights.get(name)
        return v if isinstance(v,(int,float)) and 0<v<86400 else len(groups[name])
    bins=[{"files":[],"expected":[],"weight":0} for _ in range(workers)]
    for name in sorted(groups,key=lambda name:(-weight(name),name)):
        b=min(bins,key=lambda b:b["weight"])
        b["files"].append(name);b["expected"].extend(groups[name]);b["weight"]+=weight(name)
    return [{"index":i,"files":sorted(b["files"]),"expected":sorted(b["expected"]),"weight":b["weight"]} for i,b in enumerate(bins)]

def report_nodes(path,expected):
    summary=strict_report(path,len(expected))
    nodes=_passing_nodes(Path(path).read_bytes())
    if nodes!=set(expected) or summary["count"]!=len(expected):
        raise ValueError("shard_collection_mismatch")
    return summary

def merge_reports(plan,reports,destination,minimum=MIN_FULL):
    if len(plan)!=len(reports):raise ValueError("missing_shard")
    root=ET.Element("testsuites",name="rig parallel regression")
    suite=ET.SubElement(root,"testsuite",name="pytest",errors="0",failures="0",skipped="0")
    observed=set(); elapsed=0.0
    for spec,path in zip(plan,reports):
        report_nodes(path,spec["expected"])
        nodes=set(spec["expected"])
        if observed & nodes:raise ValueError("duplicate_shard_identity")
        observed.update(nodes)
        xml=ET.parse(path).getroot()
        suites=[xml] if xml.tag=="testsuite" else list(xml.findall("testsuite"))
        for source in suites:
            elapsed+=float(source.get("time","0"))
            for case in source.findall("testcase"):suite.append(case)
    if len(observed)<minimum:raise ValueError("insufficient_full_collection")
    suite.set("tests",str(len(observed)));suite.set("time",str(elapsed))
    temp=destination.with_suffix(".tmp")
    if temp.exists() or temp.is_symlink():raise ValueError("report_destination_exists")
    ET.ElementTree(root).write(temp,encoding="utf-8",xml_declaration=True)
    strict_report(temp,minimum)
    if _passing_nodes(temp.read_bytes())!=observed:raise ValueError("aggregate_identity_mismatch")
    os.replace(temp,destination)
    return {"count":len(observed),"sha256":digest(destination)}

def clean_env(base,source):
    # No operator/provider credentials, PYTEST_ADDOPTS or Git config inherited.
    # Preserve system/toolchain paths and locale only.
    allowed=("PATH","LANG","LC_ALL","LC_CTYPE","TZ","SYSTEMROOT","WINDIR","SDKROOT","DEVELOPER_DIR")
    env={key:os.environ[key] for key in allowed if key in os.environ}
    for name in ("home","tmp","state","config","cache"):
        (base/name).mkdir(mode=0o700,exist_ok=True)
    env.update(HOME=str(base/"home"),TMPDIR=str(base/"tmp"),TMP=str(base/"tmp"),TEMP=str(base/"tmp"),
               XDG_CONFIG_HOME=str(base/"config"),XDG_CACHE_HOME=str(base/"cache"),
               AUTOMATION_RIG_STATE_DIR=str(base/"state"),PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=str(source),GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT="0",PYTHONUTF8="1")
    if os.name=="nt":
        # Path.home() and Windows program caches use these rather than HOME.
        env.update(USERPROFILE=str(base/"home"),APPDATA=str(base/"config"),LOCALAPPDATA=str(base/"cache"))
    return env

def checkout(root,base,commit,tree):
    source=base/"source"
    env=clean_env(base,source)
    subprocess.run(["git","clone","--no-local","--depth","1","--no-tags","--no-checkout",str(root),str(source)],
                   env=env,check=True,timeout=180,stdout=subprocess.DEVNULL)
    subprocess.run(["git","-C",str(source),"checkout","--detach",commit],env=env,check=True,timeout=180,stdout=subprocess.DEVNULL)
    if git(source,"rev-parse","HEAD")!=commit or git(source,"rev-parse","HEAD^{tree}")!=tree:
        raise ValueError("isolated_source_mismatch")
    # Never allow a worker to push back to the original repository.
    subprocess.run(["git","-C",str(source),"remote","remove","origin"],env=env,check=True,timeout=30)
    return source,env

def identity(root):
    if git(root,"status","--porcelain","--untracked-files=no"):raise ValueError("tracked_source_dirty")
    return {"commit":git(root,"rev-parse","HEAD"),"tree":git(root,"rev-parse","HEAD^{tree}"),
            "python":sys.version,"platform":platform.platform(),"machine":platform.machine(),
            "packages":sorted([d.metadata["Name"].lower(),d.version] for d in importlib.metadata.distributions()),
            "runner_image":[os.environ.get("ImageOS"),os.environ.get("ImageVersion")]}

def durations(path):
    if path is None:return {}
    try:
        strict_report(path,1)
        result=defaultdict(float)
        for case in ET.parse(path).getroot().iter("testcase"):
            # Timing is only a scheduling hint, never acceptance evidence.
            value=float(case.get("time","0"))
            if not 0<=value<86400:raise ValueError("invalid_timing")
            result[case.attrib["classname"]]+=value
        return result
    except (OSError,ValueError,KeyError,TypeError,ET.ParseError):
        print("Prior timing unavailable; balance by test count.",flush=True)
        return {}

def progress_snapshot(work,plan):
    rows=[]
    for spec in plan:
        slot=work/f"shard-{spec['index']}"
        row={"index":spec["index"],"expected":len(spec["expected"]),"finished":None,"failed_cases":None}
        try:
            attempts=sorted(slot.glob("attempt-*"),key=lambda p:p.stat().st_mtime_ns,reverse=True)
            if attempts:
                path=attempts[0]/"progress.json"
                if path.is_symlink() or path.stat().st_size>4096:raise ValueError()
                data=json.loads(path.read_text())
                n,f=data["finished"],data["failed_cases"]
                if data["collected"]==row["expected"] and type(n) is int and type(f) is int and 0<=f<=n<=row["expected"]:
                    row.update(finished=n,failed_cases=f)
        except (OSError,ValueError,TypeError,KeyError):pass
        rows.append(row)
    return rows

def run(root,work,destination,workers,*,prior=None,resume=False,minimum=MIN_FULL):
    root=root.resolve(strict=True);work=work.absolute();destination=destination.absolute()
    # Never use a real worktree as scratch or allow an existing path alias.
    if work.resolve()!=work or work.is_relative_to(root) or any((p/".git").exists() for p in (work,*work.parents)):
        raise ValueError("external_private_work_directory_required")
    if destination.exists() or destination.is_symlink() or destination.resolve()!=destination:raise ValueError("aggregate_destination_exists_or_aliased")
    current=identity(root)
    started=time.monotonic();initial_resources=observe();samples=[]
    if resume:
        info=work.stat()
        if not work.is_dir() or work.is_symlink() or info.st_uid!=os.getuid() or info.st_mode&0o077:
            raise ValueError("private_retained_work_required")
        plan_doc=json.loads((work/"plan.json").read_text())
        if plan_doc["identity"]!=current or plan_doc["workers"]!=workers or plan_doc["minimum"]!=minimum:
            raise ValueError("retained_run_identity_changed")
    else:
        work.mkdir(mode=0o700,parents=False,exist_ok=False)
        plan_doc=None
    # Always recollect from the exact source, even during a local retry.
    collection=Path(tempfile.mkdtemp(prefix="collect-",dir=work))
    source,env=checkout(root,collection,current["commit"],current["tree"])
    collect_file=collection/"nodes.json"
    env["RIG_CI_COLLECTION"]=str(collect_file)
    with (collection/"collection.log").open("w") as log:
        subprocess.run([sys.executable,"-B","-m","pytest","-p","engine.ci_collection","--collect-only","-q"],
                       cwd=source,env=env,stdout=log,stderr=subprocess.STDOUT,check=True,timeout=600)
    nodes=json.loads(collect_file.read_text())
    if len(nodes)<minimum:raise ValueError("full_collection_below_floor")
    if plan_doc:
        if sorted(nodes)!=plan_doc["nodes"]:raise ValueError("retained_collection_changed")
        plan=plan_doc["plan"]
        if sorted(x for s in plan for x in s["expected"])!=sorted(junit_identity(n) for n in nodes):
            raise ValueError("retained_plan_changed")
        # Recompute exact membership and no split modules; do not trust editable
        # retained plan assignment even when report digests match.
        if plan!=make_plan(nodes,workers,plan_doc["weights"]):raise ValueError("retained_partition_changed")
    else:
        measured=durations(prior)
        weights={}
        module_counts=defaultdict(int)
        for n in nodes:module_counts[n.split("::",1)[0]]+=1
        for name in module_counts:
            prefix=name[:-3].replace("/",".")
            value=sum(v for k,v in measured.items() if k==prefix or k.startswith(prefix+"."))
            if value>0:weights[name]=value
        if weights:
            average=sum(weights.values())/sum(module_counts[name] for name in weights)
            for name,count in module_counts.items():weights.setdefault(name,max(0.001,average*count))
        plan=make_plan(nodes,workers,weights)
        plan_doc={"identity":current,"workers":workers,"minimum":minimum,"nodes":sorted(nodes),"weights":weights,"plan":plan}
        json_write(work/"plan.json",plan_doc)
    # Keep collection metadata/log but reclaim its independent clone.
    shutil.rmtree(source)
    bound=digest(work/"plan.json")
    def execute(spec):
        slot=work/f"shard-{spec['index']}"
        if slot.resolve()!=slot:raise ValueError("shard_directory_aliased")
        slot.mkdir(mode=0o700,exist_ok=True)
        if slot.stat().st_uid!=os.getuid() or slot.stat().st_mode&0o077:raise ValueError("private_shard_directory_required")
        receipt=slot/"passed.json"
        if receipt.is_symlink():raise ValueError("shard_receipt_aliased")
        if resume and receipt.is_file() and not receipt.is_symlink():
            saved=json.loads(receipt.read_text());path=slot/saved["attempt"]/"junit.xml"
            if not path.resolve().is_relative_to(slot.resolve()) or path.is_symlink():raise ValueError("retained_report_scope")
            if saved["plan_sha256"]!=bound or saved["report"]!=report_nodes(path,spec["expected"]):
                raise ValueError("retained_report_changed")
            print(f"Shard {spec['index']}: retained exact passing report",flush=True)
            return path
        attempt=Path(tempfile.mkdtemp(prefix="attempt-",dir=slot));start=time.monotonic()
        source,env=checkout(root,attempt,current["commit"],current["tree"])
        path=attempt/"junit.xml"
        env["RIG_CI_PROGRESS"]=str(attempt/"progress.json")
        with (attempt/"pytest.log").open("w") as log:
            p=subprocess.run([sys.executable,"-B","-m","pytest","-p","engine.ci_collection","-ra","--durations=20",f"--junitxml={path}",*spec["files"]],
                             cwd=source,env=env,stdout=log,stderr=subprocess.STDOUT,timeout=5400)
        if p.returncode:
            print(f"Shard {spec['index']} failed; inspect {attempt/'pytest.log'}",flush=True)
            raise ValueError("shard_pytest_unsuccessful")
        summary=report_nodes(path,spec["expected"])
        if git(source,"status","--porcelain","--untracked-files=no"):raise ValueError("shard_modified_source")
        json_write(receipt,{"plan_sha256":bound,"attempt":attempt.name,"report":summary,"wall_seconds":time.monotonic()-start})
        shutil.rmtree(source)
        print(f"Shard {spec['index']}: {summary['count']} passed in {time.monotonic()-start:.1f}s",flush=True)
        return path
    print(f"Collected {len(nodes)} cases across {workers} isolated processes; retained evidence {work}",flush=True)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures=[pool.submit(execute,spec) for spec in plan]
        while True:
            done,pending=wait(futures,timeout=15)
            sample={"elapsed_seconds":round(time.monotonic()-started,2),"resources":observe(),"shards":progress_snapshot(work,plan)}
            samples.append(sample)
            # Counts only. Raw pytest logs may contain sensitive fixture details.
            print("CI progress "+json.dumps(sample,separators=(",",":")),flush=True)
            json_write(work/"performance.json",{"source":current,"workers":workers,"initial_resources":initial_resources,"samples":samples,"status":"running" if pending else "workers_finished"})
            if not pending:break
        reports=[f.result() for f in futures]
    if identity(root)!=current:raise ValueError("source_or_environment_changed")
    result=merge_reports(plan,reports,destination,minimum)
    json_write(work/"performance.json",{"source":current,"workers":workers,"initial_resources":initial_resources,"samples":samples,
               "status":"strict_parallel_regression_passed","wall_seconds":round(time.monotonic()-started,2),"report":result})
    print(json.dumps({"status":"strict_parallel_regression_passed","workers":workers,"report":result,"evidence":str(work)}))
    return result

def verify_retained(work,aggregate,*,commit,tree,minimum=MIN_FULL):
    """Bind CI attestation to the actual collection + all passing shard reports."""
    work=Path(work).resolve(strict=True);planpath=work/"plan.json"
    doc=json.loads(planpath.read_text());plan=doc["plan"]
    if (doc["identity"]["commit"]!=commit or doc["identity"]["tree"]!=tree or doc["minimum"]!=minimum
            or plan!=make_plan(doc["nodes"],doc["workers"],doc["weights"])):
        raise ValueError("parallel_plan_identity_mismatch")
    expected=[n for spec in plan for n in spec["expected"]]
    if len(expected)<minimum or len(expected)!=len(set(expected)):raise ValueError("parallel_coverage_invalid")
    summaries=[]
    for spec in plan:
        slot=work/f"shard-{spec['index']}";receipt=json.loads((slot/"passed.json").read_text())
        attempt=receipt["attempt"]
        if not re.fullmatch(r"attempt-[A-Za-z0-9_-]+",attempt):raise ValueError("shard_receipt_path_invalid")
        path=slot/attempt/"junit.xml"
        if path.resolve(strict=True)!=path or receipt["plan_sha256"]!=digest(planpath):
            raise ValueError("shard_receipt_identity_mismatch")
        summary=report_nodes(path,spec["expected"])
        if summary!=receipt["report"]:raise ValueError("shard_receipt_digest_mismatch")
        summaries.append({"index":spec["index"],"report":summary})
    report_nodes(aggregate,expected)
    return {"plan_sha256":digest(planpath),"workers":doc["workers"],"expected_count":len(expected),"shards":summaries}

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--workers",default="auto",choices=["auto","1","2","3","4","5"]);p.add_argument("--max-workers",type=int,choices=range(1,6),default=5);p.add_argument("--output",type=Path,required=True)
    p.add_argument("--work-dir",type=Path,required=True);p.add_argument("--previous-junit",type=Path);p.add_argument("--resume",action="store_true")
    a=p.parse_args(argv)
    try:
        if a.resume and a.workers=="auto":
            workers=json.loads((a.work_dir/"plan.json").read_text())["workers"]
        else:
            observed=observe();cap=choose_workers(observed,a.max_workers)
            workers=cap if a.workers=="auto" else int(a.workers)
            if workers>cap:raise ValueError("requested_workers_exceed_observed_resource_ceiling")
            print(json.dumps({"selected_workers":workers,"resource_ceiling":cap,"observed":observed}),flush=True)
        run(Path.cwd(),a.work_dir,a.output,workers,prior=a.previous_junit,resume=a.resume)
        return 0
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,subprocess.SubprocessError,ET.ParseError) as exc:
        print(f"Parallel regression blocked: {exc}. Evidence preserved at {a.work_dir}",file=sys.stderr)
        return 2
if __name__=="__main__":raise SystemExit(main())

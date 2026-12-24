"""Full PR regression evidence and conservative, exact-tree post-merge reuse.

A missing/changed source, environment, workflow, job or report always falls
back to fresh full regression. Native lifecycle acceptance is separate.
"""
from __future__ import annotations
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

WORKFLOW=".github/workflows/ci.yml"
LANES={"macos-latest","ubuntu-latest"}
SMOKE=["tests/test_registry.py::test_registry_contracts_and_references_are_valid","tests/test_ci_regression.py","tests/test_mary_commission.py::TestMaryPortable","tests/test_aharon_commission.py::TestAharonPortable","tests/test_david_commission.py::TestDavidPortable","tests/test_remaining_commission.py::TestRemainingPortable","tests/test_project_integration.py::TestIntegrationPortable","tests/test_ci_parallel.py::TestParallelPortable","tests/test_operational_commission.py::TestOperationalPortable","tests/test_delivery_intelligence.py::TestDeliveryIntelligencePortable","tests/test_showcase.py::TestPatch3Portable"]
MIN_FULL=1236
def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def command(*args):return subprocess.check_output(args,text=True,timeout=90).strip()
def git(*args):return command("git",*args)
def gh(*args):return json.loads(command("gh","api",*args))
def report(path,minimum):
    root=ET.parse(path).getroot()
    suites=[root] if root.tag=="testsuite" else list(root) if root.tag=="testsuites" else []
    if not suites:raise ValueError("missing suites")
    total=0;ids=set()
    for suite in suites:
        if suite.tag!="testsuite":raise ValueError("unknown suite")
        nodes=suite.findall("testcase")
        if int(suite.attrib["tests"])!=len(nodes) or any(int(suite.attrib.get(k,0)) for k in ("failures","errors","skipped","disabled")):raise ValueError("nonpassing or incomplete suite")
        for t in nodes:
            if any(t.find(k) is not None for k in ("failure","error","skipped")):raise ValueError("nonpassing case")
            key=(t.attrib["classname"],t.attrib["name"])
            if key in ids:raise ValueError("duplicate case")
            ids.add(key)
        total+=len(nodes)
    if total<minimum:raise ValueError("insufficient cases")
    return {"sha256":sha(path),"count":total}
def environment():
    # A local runner is not an immutable hosted image. Do not inherit its
    # full evidence across invocations, even if image variables are set.
    if os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted":return None
    values={"python":sys.version,"os":platform.system(),"machine":platform.machine(),
            "image_os":os.environ.get("ImageOS"),"image_version":os.environ.get("ImageVersion"),
            "git":git("--version"),"packages":sorted((d.metadata["Name"].lower(),d.version) for d in importlib.metadata.distributions())}
    if not values["image_os"] or not values["image_version"]:return None
    return hashlib.sha256(json.dumps(values,sort_keys=True).encode()).hexdigest()
def commit_parents():
    # A depth-1 checkout hides parents in rev-list/show traversal. The raw
    # immutable commit object still contains its exact real parents.
    header=git("cat-file","-p","HEAD").split("\n\n",1)[0]
    parents=[line.split(" ",1)[1] for line in header.splitlines() if line.startswith("parent ")]
    if any(len(x) not in (40,64) or any(c not in "0123456789abcdef" for c in x) for x in parents):
        raise ValueError("invalid commit parent")
    return parents

def identity(lane):
    if lane not in LANES:raise ValueError("lane")
    if platform.system()!={"macos-latest":"Darwin","ubuntu-latest":"Linux"}[lane]:raise ValueError("runner_os_mismatch")
    runner_environment=os.environ.get("RUNNER_ENVIRONMENT")
    if runner_environment not in {"github-hosted","self-hosted"}:raise ValueError("runner_environment_unknown")
    if git("status","--porcelain","--untracked-files=no"):raise ValueError("modified tracked files")
    return {"source_sha":git("rev-parse","HEAD"),"tree_sha":git("rev-parse","HEAD^{tree}"),
            "parents":commit_parents(),"environment":environment(),"runner_environment":runner_environment,
            "lane":lane,"repository":os.environ["GITHUB_REPOSITORY"],"run_id":int(os.environ["GITHUB_RUN_ID"]),
            "run_attempt":int(os.environ["GITHUB_RUN_ATTEMPT"]),"event":os.environ["GITHUB_EVENT_NAME"]}
def save(value):Path("ci-evidence.json").write_text(json.dumps(value,indent=2,sort_keys=True)+"\n")
def full(lane,parallel_evidence=None):
    current=identity(lane)
    if parallel_evidence is None:raise ValueError("parallel_collection_evidence_required")
    from engine.ci_parallel import verify_retained
    parallel=verify_retained(parallel_evidence,Path("regression.xml"),commit=current["source_sha"],tree=current["tree_sha"])
    performance=Path(parallel_evidence)/"performance.json"
    if not performance.is_file() or performance.is_symlink():raise ValueError("performance_observation_missing")
    save({**current,"mode":"full","report":report("regression.xml",MIN_FULL),"parallel":parallel,"performance_sha256":sha(performance)})
def compatible(old,current,run,pr,remote_commit):
    return (
        old.get("mode")=="full" and bool(current.get("environment")) and old.get("event")=="pull_request" and current.get("event")=="push"
        and all(old.get(k)==current.get(k) for k in ("tree_sha","parents","environment","lane","repository"))
        and old.get("run_id")==run.get("id") and old.get("run_attempt")==run.get("run_attempt")
        and run.get("head_sha")==pr.get("head",{}).get("sha")
        and pr.get("merge_commit_sha")==current.get("source_sha")
        and old.get("source_sha")==remote_commit.get("sha")
        and remote_commit.get("tree",{}).get("sha")==current.get("tree_sha")
        and [p["sha"] for p in remote_commit.get("parents",[])]==current.get("parents")
        and len(current.get("parents",[]))==2 and current["parents"][-1]==pr["head"]["sha"]
    )
def reuse(lane):
    current=identity(lane)
    if current["event"]!="push" or os.environ.get("GITHUB_REF")!="refs/heads/main" or os.environ.get("GITHUB_SHA")!=current["source_sha"]:return False
    api="repos/"+current["repository"]; commit=current["source_sha"]
    prs=gh(api+"/commits/"+commit+"/pulls")
    prs=[p for p in prs if p.get("base",{}).get("ref")=="main" and p.get("merge_commit_sha")==commit and p.get("merged_at")]
    # The commits-associated-PR API may omit merged_at/merge SHA; use exact pull details.
    if not prs:
        prs=[gh(api+"/pulls/"+str(p["number"])) for p in gh(api+"/commits/"+commit+"/pulls")]
        prs=[p for p in prs if p.get("base",{}).get("ref")=="main" and p.get("merge_commit_sha")==commit and p.get("merged_at")]
    if len(prs)!=1:return False
    pr=prs[0];head=pr["head"]["sha"]
    runs=gh(api+"/actions/workflows/ci.yml/runs?event=pull_request&head_sha="+head+"&per_page=30")["workflow_runs"]
    for run in runs:
        if run.get("event")!="pull_request" or run.get("status")!="completed" or run.get("conclusion")!="success" or run.get("path","").split("@")[0]!=WORKFLOW or run.get("head_sha")!=head:continue
        if run.get("head_repository",{}).get("full_name")!=current["repository"]:continue
        if not any(x.get("number")==pr["number"] for x in run.get("pull_requests",[])):continue
        rid=str(run["id"]);attempt=str(run["run_attempt"])
        jobs=gh(api+"/actions/runs/"+rid+"/attempts/"+attempt+"/jobs?per_page=100")["jobs"]
        if not any(j["name"]=="regression ("+lane+")" and j["conclusion"]=="success" for j in jobs):continue
        with tempfile.TemporaryDirectory() as d:
            command("gh","run","download",rid,"--repo",current["repository"],"--name","regression-"+lane,"--dir",d)
            folder=Path(d);old=json.loads((folder/"ci-evidence.json").read_text())
            remote=gh(api+"/git/commits/"+old["source_sha"])
            if not compatible(old,current,run,pr,remote):continue
            proof=report(folder/"regression.xml",MIN_FULL)
            if proof!=old["report"]:continue
            Path("regression.xml").write_bytes((folder/"regression.xml").read_bytes())
            save({**current,"mode":"reuse_pending_smoke","report":proof,"inherited_from":old,"pull_request":pr["number"]})
            return True
    return False
def smoke(lane):
    old=json.loads(Path("ci-evidence.json").read_text())
    now=identity(lane)
    if old["mode"]!="reuse_pending_smoke" or any(old.get(k)!=v for k,v in now.items()):raise ValueError("reuse identity changed")
    if old["report"]!=report("regression.xml",MIN_FULL):raise ValueError("inherited report changed")
    save({**old,"mode":"reused","smoke":report("smoke.xml",68)})
def main():
    p=argparse.ArgumentParser();p.add_argument("action",choices=["full","reuse","smoke"]);p.add_argument("--lane",required=True);p.add_argument("--parallel-evidence",type=Path)
    a=p.parse_args()
    if a.action=="reuse":
        try:
            reused=reuse(a.lane)
            if not reused:print("Exact successful PR identity/environment evidence did not match; running full regression.")
            return 0 if reused else 3
        except (OSError,ValueError,KeyError,TypeError,AttributeError,subprocess.SubprocessError,ET.ParseError) as e:
            print("Exact PR evidence unavailable; run full regression:",type(e).__name__);return 3
    full(a.lane,a.parallel_evidence) if a.action=="full" else smoke(a.lane)
    return 0
if __name__=="__main__":raise SystemExit(main())

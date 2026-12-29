"""Registered, fixed-operation CSV pilot effects; not a general shell tool."""
from __future__ import annotations
import ast
import json
import os
from pathlib import Path
import sys
import tempfile

from engine import project_native as n, project_pilot as pilot
from engine.project_pilot_authority import stage, WORKSPACE, identity as lane
from engine.commissioned_inputs import exact_scope, digest
from engine.permissions import PermissionDecision
from engine.process import ProcessPolicy, run_process
from engine.candidate_isolation import MacOSCandidateIsolation
from engine.runtime_paths import shared_state_root
from engine.retained_continuation import require

PERMS={
 "git.project_prepare":["git.read","git.worktree","git.stage","git.commit","process.execute","filesystem.read","filesystem.create"],
 "git.project_commit":["git.read","git.stage","git.commit","process.execute","filesystem.read","evidence.read"],
 "git.project_integrate":["git.read","git.merge","git.worktree","process.execute","filesystem.read","filesystem.create","evidence.read"],
 "testing.project_run":["testing.execute","process.execute","filesystem.read","filesystem.create","evidence.write"],
 "release.project_gate":["release.prepare","git.read","filesystem.read","evidence.read"],
}


def invoke(payload,context,tool,phases,fn):
    try:
        entry=stage.get()
        require(entry and entry[0]==payload and payload["workspace_id"]==lane(entry[1])[0]
                and payload["input"]["phase"] in phases,"project_stage_authority_missing")
        _,plan,authority=entry
        scopes=exact_scope(payload,tool,PERMS[tool]);check=context.get("_trusted_permission_check")
        def active():
            return (authority() and scopes is not None and scopes==context.get("_trusted_permission_scopes")
                    and callable(check) and all(isinstance(d:=check(k,v),PermissionDecision)
                    and d.allowed and d.reason_code=="allowed" for k,v in scopes.items()))
        require(active(),"project_stage_permission_denied")
        result=fn(plan,payload["input"]["phase"],payload["input"]["data"],active)
        require(active(),"project_stage_authority_changed")
        return {"status":"ok","reason_code":"project_stage_completed","data":result}
    except (OSError,ValueError,RuntimeError,KeyError,TypeError) as exc:
        return {"status":"blocked","reason_code":str(exc)}


def process(plan,cwd,argv,active,*,isolation=None,index=None):
    allowed=list(argv[1:]);exe=str(Path(argv[0]).resolve(strict=True))
    def permission(op):
        ok=op["executable"]==exe and op["cwd"]==str(cwd) and op["argv"]==allowed and active()
        return PermissionDecision(ok,"allowed" if ok else "permission_denied")
    env=n.GIT_ENV if argv[0]=="/usr/bin/git" else {"PATH":"/usr/bin:/bin","PYTHONDONTWRITEBYTECODE":"1"}
    if index is not None:
        require(argv[0]=="/usr/bin/git" and index.resolve()==index and index.name=="index" and
                index.parent.name.startswith("rig-index-") and index.parent.parent==Path(tempfile.gettempdir()).resolve()
                and index.parent.stat().st_uid==os.getuid() and not index.parent.stat().st_mode&0o077,
                "private_generation_index_required")
        env={**env,"GIT_INDEX_FILE":str(index)}
    result=run_process({"argv":argv,"cwd":str(cwd),"env":env,"timeout_seconds":30,"max_output_bytes":65536},
        policy=ProcessPolicy(Path(plan["workspace"]), (cwd,), {exe:[allowed]},frozenset(env),permission,
                             candidate_isolation=isolation,separate_stderr=True),
        cancel_check=lambda:not active())
    require(not result.output_truncated and result.exit_code is not None
            and result.status in {"succeeded","failed","success"},"project_process_unsettled:"+result.reason_code)
    return result


def git_write(plan,cwd,active,*args):
    result=process(plan,cwd,["/usr/bin/git",*n.GIT_FLAGS,*args],active)
    require(result.exit_code==0,"project_git_write_failed:"+args[0])


def commit(plan,cwd,active,message):
    git_write(plan,cwd,active,"-c","user.name=Automation Rig","-c","user.email=automation-rig@localhost",
              "commit","--no-verify","-m",message)


def prepare_impl(plan,phase,data,active):
    seed=plan.get("seed")
    require(data==({"seed":seed} if seed else {}),"project_prepare_input_invalid")
    project=Path(plan["project"]);candidate=Path(plan["candidate"])
    # Initial seed is explicitly part of owner preview. No other dirty commit
    # or source files are staged. Existing committed workspace stays unchanged.
    n.original_current(plan)
    require(not candidate.exists() and not Path(plan["integration"]).exists(),"project_worktree_already_exists")
    require(active(),"project_authority_expired")
    if plan["initial"]["head"] is None:
        git_write(plan,project,active,"add","--",*sorted(plan["initial"]["inventory"]))
        require(n.inventory(project)==plan["initial"]["inventory"],"project_seed_changed")
        commit(plan,project,active,"Initial approved CSV project scaffold")
    base=n.git_text(project,"rev-parse","HEAD")
    n.original_current(plan,{"baseline":base})
    if not candidate.parent.exists():candidate.parent.mkdir(mode=0o700)
    require(candidate.parent.resolve()==candidate.parent,"project_worktree_parent_changed")
    git_write(plan,project,active,"worktree","add","-b",plan["branch"],str(candidate),base)
    require(n.inventory(candidate,plan=plan)==plan["initial"]["inventory"]
            and n.git_text(candidate,"rev-parse","HEAD")==base
            and n.git_text(candidate,"branch","--show-current")==plan["branch"],"project_candidate_identity_changed")
    if seed:
        origin=Path(seed["path"])
        source_check(plan,origin,seed["source"])
        require(active() and base==seed["source"]["baseline"],"seed_authority_changed")
        (candidate/"src").mkdir()
        for rel in lane(plan)[2]:
            with (candidate/rel).open("xb") as target:
                target.write(n.safe_file(origin,rel))
        source_check(plan,candidate,seed["source"])
    return {"baseline":base,"candidate":str(candidate)}


def source_check(plan,path,source):
    require(n.scope_source(plan,path,source["baseline"])==source,"project_source_fingerprint_changed")
    # Restrict this local dependency-free pilot to a small, conventional import
    # surface. The real sandbox remains the security boundary.
    allowed={"csv","decimal","json","sys","pathlib","argparse","typing","collections","csv_core","re","io","__future__"}
    if plan.get("profile"):
        allowed={"decimal","json","sys","pathlib","typing","collections","re","io","__future__",
                 "datetime","statistics","math","itertools","operator","functools","argparse","string"}
    for rel in lane(plan)[2]:
        tree=ast.parse(n.safe_file(path,rel))
        for node in ast.walk(tree):
            if isinstance(node,ast.Import):
                require(all(v.name.split(".")[0] in allowed for v in node.names),"project_import_not_authorised")
            elif isinstance(node,ast.ImportFrom):
                require(node.level==0 and node.module and node.module.split(".")[0] in allowed,"project_import_not_authorised")
            elif isinstance(node,ast.Call) and isinstance(node.func,ast.Name):
                require(node.func.id not in {"eval","exec","compile","__import__","breakpoint"},"project_dynamic_execution_denied")


def test_impl(plan,phase,data,active):
    integrated=phase=="integration_test"
    path=Path(plan["integration"] if integrated else plan["candidate"])
    source=data["source"] if integrated else data
    source_check(plan,path,source)
    if integrated:require(n.git_text(path,"rev-parse","HEAD")==data["merge"]["commit"],"postcheck_commit_changed")
    interpreter=str(Path(sys.executable).resolve(strict=True))
    auth,_=n.host._environment(n.ROOT)
    other_worktrees=tuple(p.resolve() for p in path.parent.iterdir() if p.resolve()!=path)
    isolation=MacOSCandidateIsolation(path,n.ROOT,(shared_state_root(n.ROOT),n.ROOT/"projects",auth,*other_worktrees))
    # Original Git metadata need not be readable to project test processes.
    # Use independent per-case invocations; the child cannot write to the
    # fixture, code or host state. Never use a child-generated test summary.
    probe=process(plan,path,[interpreter,"-I","-B","-c",
        "import socket,errno; s=socket.socket();\ntry: s.bind(('127.0.0.1',0))\nexcept OSError as e: assert e.errno in (errno.EPERM,errno.EACCES)\nelse: raise RuntimeError('network permitted')"],
        active,isolation=isolation)
    require(probe.exit_code==0,"native_no_network_probe_failed")
    if plan.get("profile"):
        from engine.project_package import observe
        result=observe(plan,source,path,active,interpreter,
                       lambda argv:process(plan,path,argv,active,isolation=isolation))
        source_check(plan,path,source)
        return result
    rows=[]
    with tempfile.TemporaryDirectory(prefix="rig-csv-fixtures-",dir=path.parent) as tmp:
        fixtures=Path(tmp).resolve(strict=True)
        extended=plan.get("suite_version",bool(plan.get("corrective")))
        for case in pilot.suite_cases(extended):
            require(active(),"project_test_authority_expired")
            fixture=fixtures/(case.id+".csv");fixture.write_bytes(case.csv.encode());before=fixture.read_bytes()
            # -I prevents user-site/PYTHONPATH injection; insert only the fixed source directory.
            launch="import runpy,sys; sys.path.insert(0,sys.argv[1]); sys.argv=sys.argv[2:]; runpy.run_path(sys.argv[0],run_name='__main__')"
            if case.id=="core_parallel": launch=pilot.CORE_PROBE
            argv=[interpreter,"-I","-B","-c",launch,str(path/"src"),str(path/"src/csv_report.py"),str(fixture)]
            result=process(plan,path,argv,active,isolation=isolation)
            rows.append({"case_id":case.id,"exit_code":result.exit_code,"stdout":result.output,"stderr":result.stderr,
                         "input_before":before,"input_after":fixture.read_bytes()})
    verdict=pilot.assess_suite(rows,extended=extended)
    source_check(plan,path,source)
    if extended=="boundary" and not verdict["behavioral_checks_passed"]:
        require(active(),"project_test_authority_expired")
        payload={"workspace_id":WORKSPACE,"input":{"session_id":plan["session_id"],"phase":phase,"data":data}}
        failure={"input_sha256":digest(payload),"suite_ids":[case.id for case in pilot.BOUNDARY],
                 "failed":[k for k,v in verdict["checks"].items() if v!="passed"]}
        n._save(n._folder(n.ROOT,plan["session_id"])/(plan["round_prefix"]+phase+"-failures.json"),failure)
    require(verdict["behavioral_checks_passed"],"project_behavioral_tests_failed:"+",".join(k for k,v in verdict["checks"].items() if v!="passed"))
    return {"source":source,"passed":True,"checks":verdict["checks"],"total":len(rows),"no_egress_probe":"passed",
            "sandbox":"macos_candidate_isolation","test_plan_sha256":digest(pilot.test_plan(extended=extended)),"path":str(path),
            "observations":[{"case_id":r["case_id"],"exit_code":r["exit_code"],"stdout_sha256":n.sha(r["stdout"].encode()),
                "stderr_sha256":n.sha(r["stderr"].encode()),"input_sha256":n.sha(r["input_before"]),
                **({"input_after_sha256":n.sha(r["input_after"]),"stdout":r["stdout"],"stderr":r["stderr"]}
                   if extended else {})} for r in rows]}


def review_gate(source,test,review):
    require(test["output"]["data"]["source"]==source and test["output"]["data"]["passed"] is True
            and review["source"]==source["fingerprint"] and review["test_sha256"]==digest(test)
            and set(review["judgments"])=={"architecture","contracts","coverage","permission","security","traceability"}
            and all(v["status"]=="passed" for v in review["judgments"].values()),"project_independent_gate_failed")


def commit_impl(plan,phase,data,active):
    path=Path(plan["candidate"]);source=data["source"]
    review_gate(source,data["test"],data["review"]);source_check(plan,path,source)
    require(n.git_text(path,"rev-parse","HEAD")==source["baseline"],"candidate_baseline_changed")
    git_write(plan,path,active,"add","--",*lane(plan)[2])
    require(set(n.git_text(path,"diff","--cached","--name-only").splitlines())==set(lane(plan)[2]),"candidate_staged_scope_invalid")
    commit(plan,path,active,"Implement approved JSON CLI" if plan.get("profile") else "Implement approved CSV reporter")
    head=n.git_text(path,"rev-parse","HEAD")
    require(n.git_text(path,"rev-parse","HEAD^")==source["baseline"] and not n.git(path,"status","--porcelain","--untracked-files=all"),"candidate_commit_identity_changed")
    source_check(plan,path,source)
    return {"commit":head,"baseline":source["baseline"],"source":source["fingerprint"]}


def release_gate(plan,phase,data,active):
    source=data["source"];review_gate(source,data["test"],data["review"])
    path=Path(plan["candidate"] if phase=="merge_gate" else plan["integration"])
    expected=data["commit"]["commit"] if phase=="merge_gate" else data["merge"]["commit"]
    source_check(plan,path,source)
    require(n.git_text(path,"rev-parse","HEAD")==expected and not n.git(path,"status","--porcelain","--untracked-files=all"),"release_gate_commit_changed")
    return {"commit":expected,"source":source["fingerprint"],"decision":"integration_permitted" if phase=="merge_gate" else "release_candidate_ready",
            "production_promotion":False}


def integrate_impl(plan,phase,data,active):
    path=Path(plan["integration"]);project=Path(plan["project"]);candidate=Path(plan["candidate"])
    source=data["source"];base=source["baseline"];commit_sha=data["commit"]["commit"]
    gate=data["gate"]["output"]["data"]
    require(gate=={"commit":commit_sha,"source":source["fingerprint"],"decision":"integration_permitted","production_promotion":False},
            "moshe_integration_gate_required")
    source_check(plan,candidate,source)
    require(n.git_text(candidate,"rev-parse","HEAD")==commit_sha and n.git_text(candidate,"rev-parse","HEAD^")==base
            and not n.git(candidate,"status","--porcelain","--untracked-files=all") and not path.exists(),"integration_source_changed")
    n.original_current(plan,{"baseline":base})
    git_write(plan,project,active,"worktree","add","-b",plan["integration_branch"],str(path),base)
    git_write(plan,path,active,"merge","--ff-only",commit_sha)
    require(n.git_text(path,"rev-parse","HEAD")==commit_sha and not n.git(path,"status","--porcelain","--untracked-files=all"),"integration_commit_changed")
    source_check(plan,path,source)
    return {"commit":commit_sha,"baseline":base,"path":str(path),"postcheck_required":True}


def prepare(p,c):return invoke(p,c,"git.project_prepare",{"prepare"},prepare_impl)
def test(p,c):return invoke(p,c,"testing.project_run",{"candidate_test","integration_test"},test_impl)
def commit_candidate(p,c):return invoke(p,c,"git.project_commit",{"commit"},commit_impl)
def gate(p,c):return invoke(p,c,"release.project_gate",{"merge_gate","release_candidate"},release_gate)
def integrate(p,c):return invoke(p,c,"git.project_integrate",{"integrate"},integrate_impl)

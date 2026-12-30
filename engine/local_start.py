"""First-build scope. The provisioner allocates a port, then we verify its entire scaffold."""
from pathlib import Path
from datetime import timedelta
import json
import secrets
import tempfile

from engine import local_mac as m, local_blueprint as blueprint, local_domain as domain
from engine import project_native as n, foundation
from engine.adam_chat import safe
from engine.retained_continuation import require
from tools.workspace import provision as workspace
from tools.project.native import process


def new_inputs(root,wid,idea):
    path=m.location(root,wid)
    p=m.project_path(root,wid)
    require(p==root/"projects"/wid and p.resolve()==p and not p.is_symlink() and not p.exists()
            and not path.exists() and not path.is_symlink(),"new_workspace_required")
    brief=domain.interpret(idea)
    require(safe(idea),"invalid_description")
    hash_id=n.sha(idea.encode())
    package=dict(workspace=wid,base=None,tips={},**blueprint.compile_spec(brief,{},hash_id))
    kind="equipment reservations" if domain.schedule.enabled(package["app"]) else "records"
    payload={"request":dict(request_id="create-"+hash_id[:16],intent="new_project",workspace_id=wid),
             "name":brief["title"],
             "initial_requirements":{"items":[dict(id="REQ-001",title="Local "+kind+" · "+brief["title"],description=idea,status="proposed")]},
             "initial_backlog":{"items":[dict(id="PRJ-001",title="Review the local "+kind+" application",
                                               status="proposed",requirement_refs=["REQ-001"])]}}
    if domain.schedule.enabled(package["app"]):
        from engine.local_handoff import proposal
        payload["initial_requirements"]=proposal(package["app"],idea)["requirements"]
    scopes=workspace.permission_scopes(payload,root)
    require(scopes,"invalid_project")
    return dict(payload=payload,scopes=scopes),package


def new_preview(root,wid,owner,idea):
    n.owner_required(owner)
    commit=n.git_text(root,"rev-parse","HEAD")
    require(n.verify_checkout(root,commit),"clean_controller_required")
    init,package=new_inputs(root,wid,idea)
    return dict(session_id="local-"+secrets.token_hex(8),project_id=wid,profile="mac-records-v1",
                owner=owner,idea=idea,build=True,code_only=False,controller=commit,rollback=False,previous=[0,None],
                initialise=init,package=package,expires_at=(n.now()+timedelta(hours=48)).isoformat(),provider_invocations=0)


def provision(root,plan,state,authority):
    init=plan["initialise"]
    payload=init["payload"]
    key=plan["session_id"]+":provision"
    scopes=init["scopes"]
    require(authority() and workspace.permission_scopes(payload,root)==scopes,"provision_scope_changed")
    check=n.checker(root,plan,"intake",{k:[v] for k,v in scopes.items()},authority)
    result=n.execute_registered_skill(json.loads((root/"agents/intake.json").read_text()),
        "intake.provision",payload,workflow_id=m.identity(plan)[1],permission_check=check,state_store=state,
        idempotency_key=key,max_attempts=1,time_limit_seconds=120,repo_root=root)
    require(result["status"]=="success","project_provision_stopped")
    record,out=n.completed(state,key,"skill-intake-provision")
    require(record.task["input"]==payload and record.task["runtime_skill_owner"]=="intake"
            and out["status"]=="provisioned" and out["workspace"]["id"]==plan["project_id"],"provision_receipt_mismatch")
    return dict(execution=record.execution_id)


def baseline(p,plan,active):
    require(active() and p.resolve()==p and (p/".git").is_dir() and not (p/".git").is_symlink(),"invalid_project")
    payload=plan["initialise"]["payload"]
    port=json.loads(n.safe_file(p,"project.json"))["port"]
    low,high=foundation._configured_port_range(p.parent.parent)
    require(type(port) is int and low<=port<=high,"unexpected_allocation")
    manifest=dict(id=plan["project_id"],name=payload["name"],type="project",port=port)
    with tempfile.TemporaryDirectory() as td:
        tmp=Path(td).resolve()
        foundation.populate(tmp,manifest)
        foundation.atomic(tmp/"requirements/functional.json",payload["initial_requirements"])
        foundation.atomic(tmp/"backlog.json",payload["initial_backlog"])
        expected={str(f.relative_to(tmp)):f.read_bytes() for f in tmp.rglob("*") if f.is_file()}
    require(all(n.safe_file(p,k)==v for k,v in expected.items()),"scaffold_changed")
    require(not n.git(p,"for-each-ref") and not n.git(p,"ls-files")
            and set(n.git_text(p,"config","--local","--no-includes","--name-only","--list").splitlines())
            <={"core.repositoryformatversion","core.filemode","core.bare","core.logallrefupdates","core.ignorecase",
              "core.precomposeunicode"},"unexpected_git_state")
    def run(*argv):
        result=process({"workspace":str(p.parent.parent)},p,["/usr/bin/git",*n.GIT_FLAGS,*argv],active)
        require(result.exit_code==0,"scaffold_git_failed")
    run("symbolic-ref","HEAD","refs/heads/main")
    run("add","--",*sorted(expected))
    require(set(n.git(p,"ls-files","-z").decode().split("\0"))-{""}==set(expected)
            and all(n.git(p,"show",":"+k)==v for k,v in expected.items()),"scaffold_index_changed")
    run("-c","user.name=Automation Rig","-c","user.email=automation-rig@localhost","commit","-m","Create local records workspace")
    commit=n.git_text(p,"rev-parse","HEAD")
    require(n.git_text(p,"rev-list","--parents","-1",commit)==commit
            and set(n.git(p,"ls-tree","-rz","--name-only",commit).decode().split("\0"))-{""}==set(expected)
            and all(n.git(p,"show",commit+":"+k)==v for k,v in expected.items()),"scaffold_commit_changed")
    return dict(commit=commit)

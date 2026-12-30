"""David's bounded coordinator for the localhost records profile."""
import argparse
from datetime import timedelta
import json
from pathlib import Path
import re
import secrets
import sys
import tempfile

from engine import intervention, local_handoff as handoff
from engine import local_blueprint as blueprint
from engine import project_native as n, local_records as records
from engine.commissioned_inputs import digest, exact_scope
from engine.project_pilot_authority import valid_project, identity
from engine.runtime_paths import shared_state_root
from engine.retained_continuation import require
from tools.project.local_mac import stage, OPS
from tools.project.native import process

FIELD=r"app/fields/([a-z][a-z0-9_]{0,29})\.json"
FORM="app/form.json"


def project_path(root,wid):
    return root/"projects"/wid


def location(root,wid):
    require(valid_project(wid),"invalid_project")
    return shared_state_root(root)/"local-apps"/wid/"records.sqlite3"


def decode(p,oid):
    require(int(n.git_text(p,"cat-file","-s",oid))<=2048,"definition_too_large")
    def unique(pairs):
        require(len(pairs)==len(dict(pairs)),"duplicate_definition_key")
        return dict(pairs)
    return json.loads(n.git(p,"cat-file","blob",oid),object_pairs_hook=unique)


def blobs(p,tip):
    result={}
    for item in n.git(p,"ls-tree","-rz",tip,"--","app").split(b"\0"):
        if not item:
            continue
        meta,path=item.decode().split("\t",1)
        require(meta.startswith("100644 blob ") and (path==FORM or path in blueprint.RUNTIME or re.fullmatch(FIELD,path)),
                "app_definition_files_only")
        result[path]=meta.split()[2]
    require(len(result)<=19+len(blueprint.RUNTIME),"too_many_fields")
    return result


def code_files(p,tip):
    result={}
    for entry in n.git(p,"ls-tree","-rz",tip,"--","src","tests","static","templates").split(b"\0"):
        if not entry:
            continue
        meta,path=entry.decode().split("\t",1)
        require(meta.startswith("100644 blob ") and len(path)<=200 and
                re.fullmatch(r"(src|tests|static|templates)/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-][A-Za-z0-9_.-]*\.(py|js|mjs|css|html|json|sql|ts|tsx|svg|md)",path),
                "unsupported_code_path")
        require(path.lower() not in {k.lower() for k in result} and len(result)<500,"ambiguous_or_large_tree")
        result[path]=meta.split()[2]
    return result


def changed(p,base,tip,code=False):
    paths=set(n.git(p,"diff","--name-only","--no-renames","-z",base,tip).decode().split("\0"))-{""}
    require(paths and all((k.split("/")[0] in {"src","tests","static","templates"} if code else k==FORM or k in blueprint.RUNTIME or re.fullmatch(FIELD,k)) for k in paths),"thread_outside_scope_or_empty")
    return paths


def snapshot(p,wid,branches,code=False,build=False,idea=None):
    require(p.resolve(strict=True)==p and (p/".git").is_dir() and not (p/".git").is_symlink(),
            "independent_project_required")
    keys=n.git_text(p,"config","--local","--no-includes","--name-only","--list").splitlines()
    require(all(k in {"core.repositoryformatversion","core.filemode","core.bare","core.logallrefupdates",
                       "core.ignorecase","core.precomposeunicode","user.name","user.email",
                       "remote.origin.url","remote.origin.fetch","branch.main.remote","branch.main.merge"}
                for k in keys) and not n.git(p,"for-each-ref","refs/replace"),"unsafe_project_config")
    require(n.git_text(p,"symbolic-ref","--short","HEAD") in ("main","master")
            and not n.git(p,"status","--porcelain","--untracked-files=all"),"clean_project_main_required")
    base=n.git_text(p,"rev-parse","--verify","HEAD^{commit}")
    project=json.loads(n.safe_file(p,"project.json"))
    require(project.get("id")==wid and project.get("type")=="project" and
            n.git(p,"show",base+":project.json")==n.safe_file(p,"project.json"),"project_mismatch")
    require(len(branches)==len(set(branches))<=8,"invalid_threads")
    read=code_files if code else blobs
    files=read(p,base)
    if build:
        require(not branches and not code,"brief_has_own_threads")
        return dict(workspace=wid,base=base,tips={},**blueprint.compile_brief(p,base,files,idea))
    original=files.copy()
    resolved={}
    touched=set()
    tips={}
    for b in sorted(branches):
        require(re.fullmatch(r"rig/thread/[a-z][a-z0-9-]{0,39}",b),"invalid_thread")
        tip=n.git_text(p,"rev-parse","--verify","refs/heads/"+b+"^{commit}")
        require(n.git_text(p,"merge-base",base,tip)==base,"rebase_thread_required")
        paths=changed(p,base,tip,code)
        tree=read(p,tip)
        if not code and paths.intersection(blueprint.RUNTIME):
            # A generated branch must prove its own source before we can discard
            # and deterministically rebuild its derived changes for the union.
            require(FORM in tree and paths-blueprint.RUNTIME,"derived_only_change")
            declaration=decode(p,tree[FORM])
            require(type(declaration) is dict and "fields" not in declaration and "rules" in declaration,
                    "invalid_branch_definition")
            definitions={Path(k).stem:decode(p,v) for k,v in tree.items() if re.fullmatch(FIELD,k)}
            blueprint.verify_output(records.validate(dict(declaration,fields=definitions)),tree)
            paths=paths-blueprint.RUNTIME
        conflicts={k for k in paths & touched if files.get(k)!=tree.get(k)}
        for k in sorted(conflicts):
            reason="overlap_requires_resolution:"+k
            if code:
                require(k.endswith(".py") and k in original and k in files and k in tree and len(resolved)<16,reason)
                def source(oid):
                    require(int(n.git_text(p,"cat-file","-s",oid))<=32768,reason)
                    return n.git(p,"cat-file","blob",oid).decode()
                merged=blueprint.combine_functions(source(original[k]),resolved[k] if k in resolved else source(files[k]),
                                                   source(tree[k]),reason)
                require(len(merged.encode())<=32768 and not records.SECRET.search(merged.encode()),reason)
                resolved[k]=merged
                files[k]=blueprint.blob_id(merged.encode())
                continue
            require(k not in blueprint.RUNTIME and k in original and k in tree and k in files,reason)
            before=decode(p,original[k])
            left=json.loads(resolved[k]) if k in resolved else decode(p,files[k])
            right=decode(p,tree[k])
            require(all(type(v) is dict and v.keys()==before.keys() for v in (before,left,right)),reason)
            for attr,value in right.items():
                if k==FORM and attr=="order" and left[attr]!=value and left[attr]!=before[attr] and value!=before[attr]:
                    initial=before[attr]
                    require(all(isinstance(items,list) and all(isinstance(item,str) for item in items)
                                for items in (initial,left[attr],value)),reason)
                    require(left[attr][:len(initial)]==value[:len(initial)]==initial and
                            not set(left[attr][len(initial):]).intersection(value[len(initial):]),reason)
                    left[attr].extend(value[len(initial):])
                    continue
                if blueprint.canonical(value)!=blueprint.canonical(before[attr]):
                    require(blueprint.canonical(left[attr]) in (blueprint.canonical(value),blueprint.canonical(before[attr])),reason)
                    left[attr]=value
            body=blueprint.canonical(left)+b"\n"
            require(len(body)<=2048,"definition_too_large")
            resolved[k]=body.decode()
            files[k]=blueprint.blob_id(body)
        touched.update(paths)
        tips[b]=tip
        for key in paths-conflicts:
            if key in tree:
                files[key]=tree[key]
            else:
                files.pop(key,None)
    if code:
        require(tips and len(files)<=500 and len({k.lower() for k in files})==len(files),"invalid_code_union")
        package=dict(base=base,tips=tips,workspace=wid,files=files,changed=sorted(touched))
        if resolved:
            package.update(changes=resolved,combined=sorted(resolved),resolved_code=True)
        return package
    require(FORM in files,"form_required")
    def definition(k):
        return json.loads(resolved[k]) if k in resolved else decode(p,files[k])
    form=definition(FORM)
    require(type(form) is dict and "fields" not in form,"invalid_form")
    fields={Path(k).stem:definition(k) for k in files if re.fullmatch(FIELD,k)}
    app=records.validate(dict(form,fields=fields))
    corrections={}
    if tips and "rules" in app and not touched.intersection(blueprint.RUNTIME):
        for k,body in blueprint.sources(app).items():
            oid=blueprint.blob_id(body.encode())
            if files.get(k)!=oid:
                files[k]=oid
                corrections[k]=body
    blueprint.verify_output(app,files)
    package=dict(base=base,tips=tips,files=files,workspace=wid,app=app)
    if corrections or resolved:
        delta={**resolved,**corrections}
        for k in touched-delta.keys():
            if k in files:
                require(int(n.git_text(p,"cat-file","-s",files[k]))<=32768,"file_too_large")
                delta[k]=n.git(p,"cat-file","blob",files[k]).decode()
            else:
                delta[k]=None
        package.update(changes=delta,combined=sorted(resolved),regenerated=sorted(corrections))
    return package


def preview(root,wid,branches,owner,rollback=False,code=False,build=False,idea=None):
    n.owner_required(owner)
    path=location(root,wid)
    controller=n.git_text(root,"rev-parse","HEAD")
    require(n.verify_checkout(root,controller),"clean_controller_required")
    prev=[0,None]
    parent=None
    parent_commit=None
    require(idea is None or build,"description_requires_build")
    require(not (build and (rollback or code)),"incompatible_build")
    require(not (code and rollback),"incompatible_actions")
    if code:
        package=snapshot(project_path(root,wid),wid,branches,True)
    elif path.exists():
        with records.database(path) as db:
            if db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
                prev=list(records.current(db))
                parent=records.bundle(db,prev[1])
                parent_commit=records.source_commit(db,prev[1])
                require(parent["workspace"]==wid,"workspace_mismatch")
            if rollback:
                require(parent and not branches,"rollback_requires_history")
                row=db.execute("SELECT id FROM changes ORDER BY seq DESC LIMIT 1 OFFSET 1").fetchone()
                require(row,"no_previous_release")
                package=records.bundle(db,row[0])
                require(package["workspace"]==wid,"rollback_workspace_mismatch")
    else:
        require(not rollback,"no_previous_release")
    if not rollback and not code:
        p=project_path(root,wid)
        package=snapshot(p,wid,branches,build=build,idea=idea)
        if parent:
            records.domain.compatible(parent["app"],package["app"])
            require(all(n.git_text(p,"merge-base",tip,package["base"])==tip
                        for tip in ([parent_commit] if parent_commit else [parent["base"],*parent["tips"].values()])),"integrate_previous_release_first")
        require(prev[1]!=digest(package),"already_active")
    return dict(session_id="local-"+secrets.token_hex(8),project_id=wid,profile="mac-records-v1",
                owner=owner,idea=idea,build=build,code_only=code,controller=controller,rollback=rollback,previous=prev,package=package,
                expires_at=(n.now()+timedelta(hours=48)).isoformat(),provider_invocations=0)


def integrate(root,p,plan,active,initial=None):
    package=plan["package"]
    base=head=initial or package["base"]
    def run(*args):
        result=process({"workspace":str(p.parent.parent)},p,["/usr/bin/git",*n.GIT_FLAGS,*args],active)
        require(result.exit_code==0,"local_git_failed:"+args[0])
        return result.output.strip()
    tips=blueprint.generate(p,dict(package,base=base),plan["session_id"],active) if "changes" in package else package["tips"]
    for tip in tips.values():
        tree=run("merge-tree","--write-tree",head,tip)
        require(re.fullmatch("[a-f0-9]{40}",tree),"invalid_merge_tree")
        head=run("-c","user.name=Automation Rig","-c","user.email=automation-rig@localhost",
                 "commit-tree",tree,"-p",head,"-p",tip,"-m",plan["session_id"])
        require(re.fullmatch("[a-f0-9]{40}",head),"invalid_commit")
    if "combined" in package:
        parents=[arg for tip in sorted(set(package["tips"].values())) for arg in ("-p",tip)]
        head=run("-c","user.name=Automation Rig","-c","user.email=automation-rig@localhost",
                 "commit-tree",run("rev-parse",head+"^{tree}"),"-p",head,*parents,"-m",plan["session_id"])
        require(re.fullmatch("[a-f0-9]{40}",head),"invalid_resolution_commit")
    read=code_files if plan["code_only"] else blobs
    require(read(p,head)==package["files"],"merged_content_mismatch")
    ref=None
    if head!=base:
        changed(p,base,head,plan["code_only"])
        ref="refs/heads/rig/integration/"+plan["session_id"]
        run("update-ref",ref,head,"0"*40)
    return dict(commit=head,ref=ref,revision=digest(package),parents=tips)


def probe(package):
    app=package["app"]
    blueprint.verify_output(app,package["files"])
    raw={k:{"date":"2026-01-01","integer":"12","money":"1.2"}.get(f["kind"],"<probe>")
         for k,f in app["fields"].items()}
    records.schedule.sample(app,raw)
    data=records.values(app,raw)
    checks=blueprint.exercise(app,raw)
    try:
        records.values(app,dict.fromkeys(raw,""))
    except ValueError:
        pass
    else:
        raise ValueError("empty_input_accepted")
    with tempfile.TemporaryDirectory() as td:
        path=Path(td).resolve()/"probe"/"db"
        rev=records.activate(path,[0,None],package,"probe",lambda:True)["revision"]
        with records.database(path,write=True) as db:
            key=db.execute("INSERT INTO entries(rev,body) VALUES(?,?)",(rev,json.dumps(data))).lastrowid
            if "rules" in app:
                records.domain.index(db,rev,app,key,data)
                require(json.loads(db.execute("SELECT body FROM app_views WHERE rev=? AND entry=?",(rev,key)).fetchone()[0])==data,"projection_failed")
                if records.schedule.enabled(app):
                    conflict=records.values(app,dict(raw,equipment="kit-1",start="09:30",end="10:30"))
                    try:
                        records.domain.index(db,rev,app,key+1,conflict)
                    except ValueError as err:
                        require(str(err)=="booking_conflict","unexpected_booking_failure")
                    else:
                        raise ValueError("overlap_accepted")
                    slots=records.schedule.agenda(db,rev,raw["day"],0)
                    require(len(slots)==1 and slots[0][0]==key and
                            "&lt;probe&gt;" in records.page(app,rev,"",slots,day=raw["day"]),"agenda_failed")
                    checks["overlap_rejected"]=True
                if app["rules"]["unique"]:
                    try:
                        records.domain.index(db,rev,app,key+1,data)
                    except ValueError as err:
                        require(str(err)=="unique_constraint_conflict","unexpected_constraint")
                    else:
                        raise ValueError("duplicate_accepted")
        with records.database(path) as db:
            row=db.execute("SELECT id,body,created FROM entries WHERE rev=?",(rev,)).fetchone()
            require(json.loads(row[1])==data and "<probe>" not in records.page(app,rev,"",[],row),
                    "roundtrip_failed")
    return dict(revision=rev,empty_rejected=True,roundtrip=True,print_render=True,checks=checks)


def login_preview(root,wid,owner):
    n.owner_required(owner)
    path=location(root,wid)
    controller=n.git_text(root,"rev-parse","HEAD")
    require(n.verify_checkout(root,controller),"clean_controller_required")
    with records.database(path) as db:
        current=list(records.current(db))
        package=records.bundle(db,current[1])
        require(package["workspace"]==wid,"wrong_release_workspace")
        records.health(db,current[1])
    return dict(session_id="local-"+secrets.token_hex(8),project_id=wid,profile="mac-records-v1",
                owner=owner,build=False,code_only=False,controller=controller,rollback=False,
                previous=current,package=package,login_only=True,provider_invocations=0,
                expires_at=(n.now()+timedelta(hours=48)).isoformat())


STEPS={
    "provision":("Adam","Provisioning a new project"),
    "baseline":("Idris","Checking and committing the generated scaffold"),
    **{k:v for k,v in handoff.PHASES.items() if k!="lesson"},
    "candidate_check":("Noah","Testing the candidate"),
    "merge_local":("Idris","Integrating independent changes"),
    "check_local":("Noah","Checking the integrated package"),
    "assess_local":("Solomon","Verifying tests and integration evidence"),
    "lesson":handoff.PHASES["lesson"],
    "promote_local":("Moshe","Activating the local release"),
    "rollback_local":("Moshe","Restoring the prior release"),
    "login_local":("Moshe","Installing and probing the login service"),
    "advance_main":("Idris","Fast-forwarding the verified application branch"),
}


def journal(root,wid):
    """Only receipt metadata. Absence of confirmation is not evidence of failure."""
    from engine.structured_host import private_json
    location(root,wid)
    base=shared_state_root(root)/"plans"
    require(base.resolve()==base,"linked_plans")
    rows=[]
    for folder in base.glob("local-*"):
        if not re.fullmatch(r"local-[0-9a-f]{16}",folder.name) or folder.resolve()!=folder:
            continue
        try:
            plan=private_json(folder/"goal.json")
            if plan.get("project_id")!=wid or plan.get("session_id")!=folder.name:
                continue
            steps=[]
            for phase,(name,label) in STEPS.items():
                marker=folder/(phase+".started")
                if not marker.exists():
                    continue
                done=folder/(phase+".done")
                failed=folder/(phase+".failed")
                steps.append(dict(agent=name,label=label,phase=phase,
                    failure=intervention.classify(private_json(failed)["code"]) if failed.exists() else None,
                    execution=private_json(done)["execution"] if done.exists() else None))
            rows.append(dict(session=folder.name,created=(folder/"goal.json").stat().st_mtime,
                             steps=steps,complete=(folder/"receipts.json").is_file()))
            pending=(folder/"review.json").is_file() and not (folder/"promotion.started").exists() and not rows[-1]["complete"]
            if pending:
                if (folder/"revoked.json").exists():
                    rows[-1]["revoked"]=True
                else:
                    rows[-1]["awaiting_activation"]=True
            rows[-1]["intervention"]=None if pending else intervention.review(rows[-1])
        except (ValueError,KeyError,OSError,TypeError,AttributeError):
            continue
    return {"runs":sorted(rows,key=lambda r:r["created"],reverse=True)[:5],"provider_invocations":0}


def execute(root,plan,confirmed,*,promotion=None):
    from engine.conversation import emit
    emit("David","Checking goal, source and previous release")
    require(confirmed==digest(plan),"goal_changed")
    wid=plan["project_id"]
    package=plan["package"]
    path=location(root,wid)
    sid=plan["session_id"]
    p=project_path(root,wid)
    creating=plan.get("initialise",False)
    replay=promotion is not None
    require(not replay or "handoff" in plan,"unexpected_promotion")
    initial=None
    def stable():
        require(n.verify_checkout(root,plan["controller"]) and n.now()<n.datetime.fromisoformat(plan["expires_at"]),
                "controller_changed_or_expired")
        if creating and initial is None:
            from engine.local_start import new_inputs
            require(new_inputs(root,wid,plan["idea"])==(plan["initialise"],package),"scaffold_plan_changed")
        elif plan.get("login_only"):
            with records.database(path) as db:
                require(list(records.current(db))==plan["previous"] and
                        records.bundle(db,plan["previous"][1])==package,"release_changed")
        elif not plan["rollback"]:
            require(snapshot(p,wid,list(package["tips"]),plan["code_only"],plan["build"],plan.get("idea"))==(dict(package,base=initial) if creating else package),"branch_changed")
    if not replay:
        stable()
    if plan.get("advance"):
        require(not plan.get("login_only") and not plan["code_only"] and not plan["rollback"]
                and (creating or n.git_text(p,"symbolic-ref","--short","HEAD")=="main"),"application_main_required")
    store=n._approval_store(root)
    row=dict(approval_ref=sid+"-owner",principal="release",action="release.prepare",
             approval_kind="release_promotion",resource=dict(resource="local_records",workspace_id=wid,
             operation="rollback" if plan["rollback"] else "promote",goal_sha256=confirmed),
             approved_by=plan["owner"],fingerprint=confirmed,source_fingerprint=digest(package),
             target_fingerprint=digest(plan["previous"]),expires_at=plan["expires_at"],
             rationale="One exact local records release including scoped checks and local integration.")
    if "handoff" in plan:
        row.update(principal="development",action="git.merge",approval_kind="permission_grant",
                   resource=dict(resource="local_integration",workspace_id=wid,goal_sha256=confirmed),
                   rationale="Build the reviewed equipment brief with scoped role checks. Pause before activation.")
    require(replay or store.lookup(row["approval_ref"]) is None,"goal_already_started_check_status")
    if creating:
        row["rationale"]+=" Create a new independent scaffold, allocate its dashboard port and commit only the validated template."
    if plan.get("advance"):
        row["rationale"]+=" After any required activation review, includes a fast-forward of this project main after verified activation."
    if plan.get("login_only"):
        row["resource"]["operation"]="install_login"
        row["rationale"]="Start this active local release at login with the exact reviewed controller and port."
    if plan["code_only"]:
        row.update(principal="development",action="git.merge",approval_kind="permission_grant",
                   resource=dict(resource="local_integration",workspace_id=wid,goal_sha256=confirmed),
                   rationale="Create one pinned integration branch without execution, main update or promotion.")
    require(re.fullmatch("local-[0-9a-f]{16}",sid),"invalid_session")
    directory=shared_state_root(root)/"plans"/sid
    require(directory.resolve()==directory,"invalid_plan_directory")
    if not replay:
        directory.mkdir(mode=0o700,parents=True,exist_ok=False)
        n._save(directory/"goal.json",plan)
        n.ensure_record(store,row)
    approved=[row]
    state=n.ExecutionStateStore(n.shared_state_database(root))
    def authority():
        for expected in approved:
            old=store.lookup(expected["approval_ref"])
            if not old or not all(old.get(k)==v for k,v in expected.items()):
                return False
        return (not store.lookup(sid+"-stop") and not (directory/"revoked.json").exists()
                and not (directory/"revoked.json").is_symlink()
                and n.now()<n.datetime.fromisoformat(plan["expires_at"]) and digest(plan)==confirmed)
    receipts={}
    def step(name,operation,phase=None):
        phase=phase or name
        role,tool,perms=OPS[name]
        skill=role+"."+name
        payload=dict(workspace_id=wid,input=dict(session_id=sid,phase=name,data=dict(
                     goal=confirmed,revision=digest(package),prior=digest(receipts))))
        scopes=exact_scope(payload,tool,perms)
        require(scopes and authority(),"invalid_local_authority")
        check=n.checker(root,plan,role,{k:[v] for k,v in scopes.items()},authority)
        key=sid+":"+phase
        if replay:
            handoff.recheck(root,skill,payload,check)
            rec,out=n.completed(state,key,"skill-"+skill.replace(".","-"))
            require(rec.task["input"]==payload and rec.task["runtime_skill_owner"]==role
                    and rec.task["runtime_parent_workflow_id"]==identity(plan)[1] and out["status"]=="ok",
                    "receipt_mismatch")
            receipts[phase]=dict(execution=rec.execution_id,result=out["data"])
            return out["data"]
        emit(*STEPS[phase])
        n._save(directory/(phase+".started"),dict(phase=phase,goal=confirmed))
        token=stage.set((payload,authority,operation))
        try:
            result=n.execute_registered_skill(json.loads((root/"agents"/(role+".json")).read_text()),
                skill,payload,workflow_id=identity(plan)[1],permission_check=check,state_store=state,
                idempotency_key=key,max_attempts=1,time_limit_seconds=900,repo_root=root)
        finally:
            stage.reset(token)
        if result["status"]!="success":
            out=result.get("output") or {}
            detail=(out.get("result") or out) if isinstance(out,dict) else {}
            error=result.get("error")
            code=(detail.get("reason_code") if isinstance(detail,dict) else None) or (error.get("code") if isinstance(error,dict) else "blocked")
            n._save(directory/(phase+".failed"),dict(code=intervention.classify(code)))
            emit("David","Review required · "+intervention.PHASES[phase][0])
            raise ValueError(name+":"+str(code))
        rec,out=n.completed(state,key,"skill-"+skill.replace(".","-"))
        require(rec.task["input"]==payload and rec.task["runtime_skill_owner"]==role and out["status"]=="ok",
                "receipt_mismatch")
        receipts[phase]=dict(execution=rec.execution_id,result=out["data"])
        n._save(directory/(phase+".done"),dict(execution=rec.execution_id,revision=digest(package)))
        return out["data"]
    if creating and replay:
        from tools.workspace import provision as workspace
        init=plan["initialise"]
        payload=init["payload"]
        require(authority() and workspace.permission_scopes(payload,root)==init["scopes"],"provision_scope_changed")
        check=n.checker(root,plan,"intake",{k:[v] for k,v in init["scopes"].items()},authority)
        handoff.recheck(root,"intake.provision",payload,check)
        record,out=n.completed(state,sid+":provision","skill-intake-provision")
        require(record.task["input"]==payload and record.task["runtime_skill_owner"]=="intake"
                and record.task["runtime_parent_workflow_id"]==identity(plan)[1]
                and out["status"]=="provisioned" and out["workspace"]["id"]==wid,"provision_receipt_mismatch")
        receipts["provision"]=dict(execution=record.execution_id)
        initial=step("merge_local",None,"baseline")["commit"]
        stable()
    elif creating:
        from engine.local_start import provision,baseline
        stable()
        emit(*STEPS["provision"])
        n._save(directory/"provision.started",dict(goal=confirmed))
        receipt=provision(root,plan,state,authority)
        receipts["provision"]=receipt
        n._save(directory/"provision.done",receipt)
        initial=step("merge_local",lambda active:baseline(p,plan,active),"baseline")["commit"]
        stable()
    if plan.get("login_only"):
        from engine.local_login import install
        stable()
        service=step("login_local",lambda active:install(root,plan["controller"],path,wid,plan["login"],active))
        n._save(directory/"receipts.json",receipts)
        return dict(status="login_installed",session_id=sid,service=service,provider_invocations=0)
    if plan["code_only"]:
        result=step("merge_local",lambda active:integrate(root,p,plan,active))
        stable()
        n._save(directory/"receipts.json",receipts)
        return dict(status="integration_ready_for_testing",integration=result,session_id=sid,
                    main_changed=False,release_approved=False,provider_invocations=0)
    if "handoff" in plan:
        stable()
        handoff.consult(root,plan,state,authority,directory,receipts,replay=replay)
    candidate=step("check_local",lambda active:probe(package),"candidate_check")
    merged=None if plan["rollback"] else step("merge_local",lambda active:integrate(root,p,plan,active,initial))
    def integrated_probe(active):
        if merged:
            require(active() and blobs(p,merged["commit"])==package["files"],"integration_evidence_mismatch")
        return probe(package)
    tested=step("check_local",integrated_probe)
    def assess(active):
        stable()
        rev=digest(package)
        require(candidate==tested and tested["checks"]["count"]==2*len(package["app"]["fields"])
                and tested["revision"]==rev and all(tested[k] is True for k in ("empty_rejected","roundtrip","print_render")),
                "test_evidence_mismatch")
        if merged:
            require(merged["revision"]==rev and blobs(p,merged["commit"])==package["files"],
                    "integration_evidence_mismatch")
        profile="fixed_records_profile"
        if records.schedule.enabled(package["app"]):
            require(tested["checks"].get("overlap_rejected") is True,"missing_booking_evidence")
            profile=records.schedule.PROFILE
        return dict(revision=rev,evidence=digest(receipts),scope=profile)
    checked=digest(receipts)
    assessment=step("assess_local",assess)
    if "handoff" in plan:
        handoff.lesson(root,plan,state,authority,directory,receipts,replay)
        stable()
        if replay:
            require(assessment==dict(assess(authority),evidence=checked),"review_evidence_mismatch")
        require(merged["ref"] and n.git_text(p,"rev-parse",merged["ref"])==merged["commit"],
                "integration_ref_changed")
        review=dict(goal=confirmed,workspace=wid,session_id=sid,controller=plan["controller"],
                    expires_at=plan["expires_at"],integration=merged,previous=plan["previous"],
                    checks=tested,assessment=assessment,advance=bool(plan.get("advance")),
                    login_port=plan.get("login",{}).get("port"),evidence=digest(receipts),
                    executions={k:v["execution"] for k,v in receipts.items()},
                    lesson=receipts["lesson"]["result"],requirements=plan["handoff"]["requirements"])
        if not replay:
            n._save(directory/"review.json",review)
            return dict(status="activation_review_required",session_id=sid,review=review,
                        promotion=digest(review),main_changed=False,provider_invocations=0)
        require(authority() and digest(review)==promotion and handoff.private_json(directory/"review.json")==review
                and not (directory/"promote_local.started").exists(),"review_evidence_mismatch")
        release_row=dict(row,approval_ref=sid+"-activation",principal="release",action="release.prepare",
            approval_kind="release_promotion",fingerprint=promotion,
            resource=dict(resource="local_records",workspace_id=wid,operation="promote",goal_sha256=confirmed),
            rationale="Owner approved one activation of the assessed integration, including reviewed options.")
        require(store.lookup(release_row["approval_ref"]) is None,"goal_already_started_check_status")
        with (directory/"promotion.started").open("x") as marker:
            marker.write(promotion)
        n.ensure_record(store,release_row)
        approved.append(release_row)
        replay=False
    def promote(active):
        stable()
        require(assessment["revision"]==digest(package) and assessment["evidence"]==checked,
                "review_evidence_mismatch")
        if merged and merged["ref"]:
            require(n.git_text(p,"rev-parse",merged["ref"])==merged["commit"],"integration_ref_changed")
        return records.activate(path,plan["previous"],package,sid,active,rollback=plan["rollback"],
                                commit=merged["commit"] if merged else None)
    release=step("rollback_local" if plan["rollback"] else "promote_local",promote)
    if "login" in plan:
        n._save(directory/"release.json",receipts)
        from engine.local_login import install
        stable()
        step("login_local",lambda active:install(root,plan["controller"],path,wid,plan["login"],active))
    if plan.get("advance"):
        def advance(active):
            stable()
            commit=merged["commit"]
            start=initial or package["base"]
            require(merged["ref"] and n.git_text(p,"symbolic-ref","--short","HEAD")=="main"
                    and n.git_text(p,"rev-parse",merged["ref"])==commit
                    and n.git_text(p,"merge-base",start,commit)==start
                    and blobs(p,commit)==package["files"] and active(),"integration_ref_changed")
            changed(p,start,commit)
            require(not n.git(p,"ls-files","--others","--ignored","--exclude-standard","--","app")
                    and not any(x[:1]==b"S" or x[:1].islower() for x in n.git(p,"ls-files","-v","-z").split(b"\0")),
                    "application_hidden_files")
            require(status(path,wid)["session_id"]==sid and n.git_text(p,"rev-parse","HEAD")==start
                    and active(),"release_changed")
            result=process({"workspace":str(p.parent.parent)},p,
                ["/usr/bin/git",*n.GIT_FLAGS,"merge","--ff-only","--no-overwrite-ignore",commit],active)
            require(result.exit_code==0 and n.git_text(p,"rev-parse","HEAD")==commit
                    and not n.git(p,"status","--porcelain"),"check_project_main_after_activation")
            return dict(commit=commit)
        step("merge_local",advance,"advance_main")
    n._save(directory/"receipts.json",receipts)
    return dict(status="activated",main_changed=bool(plan.get("advance")),session_id=sid,release=release,integration=merged,
                receipts=receipts,provider_invocations=0)


def status(path,wid):
    with records.database(path) as db:
        seq,rev=records.current(db)
        require(rev and records.bundle(db,rev)["workspace"]==wid,"no_active_release")
        records.health(db,rev)
        session=db.execute("SELECT goal FROM changes WHERE seq=?",(seq,)).fetchone()[0]
        return dict(status="active",generation=seq,revision=rev,session_id=session,
                    source=records.source_commit(db,rev) or records.bundle(db,rev)["base"],records=db.execute("SELECT COUNT(*) FROM entries").fetchone()[0])


def inventory(root):
    """Only activation metadata for known workspaces. Never expose record values or paths."""
    result=[]
    projects=root/"projects"
    if projects.resolve()!=projects or not projects.is_dir():
        return result
    for directory in sorted(projects.iterdir()):
        wid=directory.name
        if not valid_project(wid) or directory.is_symlink() or not directory.is_dir():
            continue
        try:
            path=location(root,wid)
            if not path.is_file():
                continue
            with records.database(path) as db:
                generation,rev=records.current(db)
                package=records.bundle(db,rev)
                require(package["workspace"]==wid,"workspace_changed")
                result.append(dict(id=wid,generation=generation,revision=rev[:12],state="Installed"))
        except (OSError,ValueError,TypeError,KeyError,records.sqlite3.Error):
            result.append(dict(id=wid,state="Check required"))
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    commands=parser.add_subparsers(dest="action",required=True)
    for cmd in ("login","build","combine","ship","rollback","serve","status"):
        sub=commands.add_parser(cmd)
        sub.add_argument("workspace")
        if cmd in ("login","build","combine","ship","rollback"):
            sub.add_argument("--owner",required=True)
        if cmd=="build":
            sub.add_argument("--idea")
        if cmd in ("ship","combine"):
            sub.add_argument("--branch",action="append",default=[])
        if cmd in ("login","build","ship"):
            sub.add_argument("--login-port",type=int,required=cmd=="login")
        if cmd=="serve":
            sub.add_argument("--port",type=int,required=True)
    a=parser.parse_args()
    root=Path(__file__).resolve().parents[1]
    wid=a.workspace
    path=location(root,wid)
    if a.action in ("login","build","combine","ship","rollback"):
        if a.action=="login":
            plan=login_preview(root,wid,a.owner)
        else:
            plan=preview(root,wid,getattr(a,"branch",[]),a.owner,a.action=="rollback",a.action=="combine",a.action=="build",getattr(a,"idea",None))
        if getattr(a,"login_port",None) is not None:
            from engine.local_login import prepare
            plan["login"]=prepare(root,plan["controller"],path,wid,a.login_port)
        require(not (plan.get("build") and records.schedule.enabled(plan["package"]["app"])),
                "use_owner_console_for_booking_build")
        fp=digest(plan)
        print(json.dumps(dict(plan,goal=fp),indent=2))
        require(input("Type APPROVE for this local "+a.action+" only > ")=="APPROVE","cancelled")
        with n.lock(root):
            print(json.dumps(execute(root,plan,fp),indent=2))
    else:
        print(json.dumps(status(path,wid),indent=2))
        if a.action=="serve":
            import uvicorn
            require(1024<=a.port<=65535 and sys.stdout.isatty(),"interactive_terminal_and_high_port_required")
            import socket
            with socket.socket() as sock:
                sock.bind(("127.0.0.1",a.port))
                password=secrets.token_urlsafe(24)
                print(f"http://127.0.0.1:{a.port}/  user owner  temporary password {password}")
                uvicorn.Server(uvicorn.Config(records.server(path,a.port,password,wid),
                    host="127.0.0.1",port=a.port,access_log=False,proxy_headers=False)).run(sockets=[sock])


if __name__=="__main__":
    try:
        main()
    except (ValueError,TypeError,RuntimeError,OSError,EOFError,records.sqlite3.Error) as exc:
        print(json.dumps(dict(status="blocked",reason=str(exc),automatic_retry=False)))
        sys.exit(1)

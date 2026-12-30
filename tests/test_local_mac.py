import json
import subprocess
from pathlib import Path
import pytest
from engine import local_mac as m, local_records as r
from engine.project_native import ApprovalStore

pytestmark=pytest.mark.integration


def git(p,*args):
    return subprocess.check_output(["git","-C",str(p),*args],text=True).strip()


def field(label="Name",kind="text"):
    return json.dumps(dict(label=label,kind=kind,required=True))


@pytest.fixture
def rig(tmp_path,monkeypatch):
    base=tmp_path.resolve()
    root=Path(__file__).resolve().parents[1]
    p=base/"projects"/"ledger"
    monkeypatch.setattr(m,"project_path",lambda root,wid:p)
    (p/"app/fields").mkdir(parents=True)
    git(p,"init","-b","main")
    git(p,"config","user.name","Test")
    git(p,"config","user.email","test@localhost")
    (p/"project.json").write_text('{"id":"ledger","type":"project"}')
    (p/"app/form.json").write_text('{"title":"Ledger"}')
    (p/"app/fields/name.json").write_text(field())
    git(p,"add",".")
    git(p,"commit","-m","base")
    for branch,key in [("one","notes"),("two","money"),("three","notes")]:
        other=base/branch
        git(p,"worktree","add","-b","rig/thread/"+branch,str(other),"main")
        (other/f"app/fields/{key}.json").write_text(field(branch,key))
        git(other,"add",".")
        git(other,"commit","-m",branch)
    monkeypatch.setattr(m,"shared_state_root",lambda root:base)
    monkeypatch.setattr(m.n,"shared_state_database",lambda root:base/"rig.db")
    monkeypatch.setattr(m.n,"_approval_store",lambda root:ApprovalStore(base/"approvals.db"))
    monkeypatch.setattr(m.n.LazyGrantStore,"grant_sets_for",lambda *a,**kw:{k:[] for k in ("agent","workflow","workspace")})
    monkeypatch.setattr(m.n,"verify_checkout",lambda *a:True)
    original=m.n.git_text
    monkeypatch.setattr(m.n,"git_text",lambda path,*args,**kw:"a"*40 if path==root else original(path,*args,**kw))
    return root,p,m.location(root,"ledger")


def plan(root,*names,rollback=False):
    return m.preview(root,"ledger",["rig/thread/"+s for s in names],"Test Reviewer",rollback)


def run(root,a):
    return m.execute(root,a,m.digest(a))


def test_registered_local_release(rig):
    root,p,path=rig
    first=run(root,plan(root))
    before=git(p,"rev-parse","main")
    result=run(root,plan(root,"one","two"))
    assert result["provider_invocations"]==0 and git(p,"rev-parse","main")==before
    assert len(result["receipts"])==5
    tip=result["integration"]["commit"]
    for name in ("one","two"):
        git(p,"merge-base","--is-ancestor","rig/thread/"+name,tip)
    with r.database(path,write=True) as db:
        rev=r.current(db)[1]
        assert set(r.bundle(db,rev)["app"]["fields"])=={"money","name","notes"}
        db.execute("INSERT INTO entries(rev,body) VALUES(?,?)",(rev,'{"name":"Alex","money":"2.00","notes":"note"}'))
    rollback=plan(root,rollback=True)
    assert run(root,rollback)["release"]["revision"]==first["release"]["revision"]
    assert m.status(path,"ledger")["records"]==1
    with pytest.raises(ValueError,match="already_started"):
        run(root,rollback)


def test_overlap_and_stale(rig):
    root,p,path=rig
    with pytest.raises(ValueError,match="overlap"):
        plan(root,"one","three")
    a=plan(root,"one")
    git(p,"update-ref","refs/heads/rig/thread/one",git(p,"rev-parse","rig/thread/two"))
    with pytest.raises(ValueError,match="branch_changed"):
        run(root,a)
    assert not path.exists()


def test_activation_atomicity_and_stale_generation(tmp_path,monkeypatch):
    path=tmp_path.resolve()/"private"/"db"
    first=dict(workspace="ledger",app=dict(title="One",fields=dict(name=json.loads(field()))))
    second=dict(first,app=dict(first["app"],title="Two"))
    active=lambda:True
    rev=r.activate(path,[0,None],first,"demo",active)["revision"]
    with pytest.raises(ValueError,match="stale_release"):
        r.activate(path,[0,None],second,"other",active)
    bad=dict(first,app=dict(first["app"],fields=dict(name=json.loads(field(kind="date")))))
    with pytest.raises(ValueError,match="destructive"):
        r.activate(path,[1,rev],bad,"bad",active)
    def fail(*args):
        raise ValueError("probe_failed")
    monkeypatch.setattr(r,"health",fail)
    with pytest.raises(ValueError,match="probe_failed"):
        r.activate(path,[1,rev],second,"failed",active)
    with r.database(path) as db:
        assert r.current(db)==(1,rev) and db.execute("SELECT count(*) FROM releases").fetchone()==(1,)


def test_denied_without_authority():
    from tools.project.local_mac import promote_local
    assert promote_local({}, {})["status"]=="blocked"


def test_browser_contract(tmp_path):
    import httpx
    import asyncio
    import re
    port=9488
    host="http://127.0.0.1:9488"
    path=tmp_path.resolve()/"private"/"db"
    package=dict(workspace="ledger",app=dict(title="One",fields=dict(name=json.loads(field()))))
    rev=r.activate(path,[0,None],package,"demo",lambda:True)["revision"]
    async def check():
        api=r.server(path,port,"test","ledger")
        async with httpx.AsyncClient(base_url=host,transport=httpx.ASGITransport(app=api)) as c:
            assert (await c.get("/")).status_code==401
            c.auth=("owner","test")
            assert (await c.get("/",headers={"Host":"invalid"})).status_code==403
            page=await c.get("/")
            token=re.search('name="_csrf" value="(.*?)"',page.text)[1]
            data=dict(_csrf=token,_rev=rev,name="<script>")
            assert (await c.post("/save",data=data)).status_code==403
            c.headers["Origin"]=host
            for k,v,code in [("_csrf","bad",403),("_rev","bad",409),("name","",422)]:
                assert (await c.post("/save",data={**data,k:v})).status_code==code
            assert (await c.post("/save",data=data)).status_code==303
            page=await c.get("/record/1")
            assert "&lt;script&gt;" in page.text and "<script>" not in page.text
    asyncio.run(check())


def test_combine_code_only(rig):
    root,p,path=rig
    branches=["rig/thread/backend","rig/thread/frontend"]
    for b,name in zip(branches,["src/api.py","static/view.js"]):
        folder=p.parent.parent/b.split("/")[-1]
        git(p,"worktree","add","-b",b,str(folder),"main")
        (folder/name).parent.mkdir()
        (folder/name).write_text("raise SystemExit(1)" if name.endswith(".py") else "// UI")
        git(folder,"add",".")
        git(folder,"commit","-m",b)
    a=m.preview(root,"ledger",branches,"Test Reviewer",code=True)
    out=run(root,a)
    assert out["status"]=="integration_ready_for_testing" and not path.exists()
    assert git(p,"rev-parse","main")==a["package"]["base"]
    assert git(p,"show",out["integration"]["commit"]+":src/api.py")=="raise SystemExit(1)"


def brief(p):
    data=dict(title="Field work",theme="midnight",print_title="Work order",
              fields=[dict(key="name",label="Name",required=True,kind="text"),
                      dict(key="price",label="Total",required=True,kind="money"),
                      dict(key="when",label="Date",required=False,kind="date")])
    file=p/"requirements/local-app.json"
    file.parent.mkdir(exist_ok=True)
    file.write_text(json.dumps(data))
    git(p,"add",m.blueprint.BRIEF)
    git(p,"commit","-m","brief")
    return file


def test_build_profile(rig):
    root,p,path=rig
    brief(p)
    base=git(p,"rev-parse","HEAD")
    a=m.preview(root,"ledger",[],"Test Reviewer",build=True)
    result=run(root,a)
    assert result["receipts"]["check_local"]["result"]["checks"]["count"]==6
    merged=result["integration"]
    assert set(merged["parents"])=={"layout","model"}
    assert git(p,"rev-parse","HEAD")==base and not git(p,"status","--porcelain")
    for parent in merged["parents"].values():
        assert git(p,"rev-parse",parent+"^")==base
        git(p,"merge-base","--is-ancestor",parent,merged["commit"])
    assert m.status(path,"ledger")["source"]==merged["commit"]
    with pytest.raises(ValueError,match="integrate_previous"):
        m.preview(root,"ledger",[],"Test Reviewer",build=True)
    git(p,"merge","--ff-only",merged["commit"])
    assert m.snapshot(p,"ledger",[])["app"]==a["package"]["app"]
    with r.database(path) as db:
        assert r.bundle(db,r.current(db)[1])["app"]==a["package"]["app"]


def test_invalid_brief_and_stale_input(rig):
    root,p,path=rig
    file=brief(p)
    a=m.preview(root,"ledger",[],"Test Reviewer",build=True)
    doc=json.loads(file.read_text())
    doc["fields"].append(doc["fields"][0])
    file.write_text(json.dumps(doc))
    with pytest.raises(ValueError,match="clean_project"):
        run(root,a)
    git(p,"commit","-am","bad")
    with pytest.raises(ValueError,match="duplicate_field"):
        m.preview(root,"ledger",[],"Test Reviewer",build=True)
    assert not path.exists()


def test_login_configuration_and_target(rig):
    import plistlib
    from engine import local_login
    root,p,path=rig
    cfg=local_login.configuration(root,"b"*40,path,"ledger",9410)
    assert plistlib.loads(plistlib.dumps(cfg))==cfg
    assert cfg["Label"]=="local.automation-rig.ledger"
    argv=cfg["ProgramArguments"]
    assert argv[1:4]==["-I","-B","-c"] and argv[-2:]==["ledger","9410"]
    compile(argv[4],"<login>","exec")
    assert "password" not in str(cfg)
    with pytest.raises(ValueError):
        local_login.configuration(root,"b"*40,path,"../bad",9410)
    with pytest.raises(ValueError):
        local_login.configuration(root,"b"*40,path,"ledger",0)


def test_inventory_scope(rig,monkeypatch):
    from engine.monitor import create_app
    root,p,path=rig
    monkeypatch.setattr(m,"project_path",lambda root,wid:p)
    package=plan(root)["package"]
    r.activate(path,[0,None],package,"demo",lambda:True)
    with r.database(path,write=True) as db:
        db.execute("INSERT INTO entries(rev,body) VALUES(?,?)",(r.current(db)[1],'{"name":"secret name"}'))
    rows=m.inventory(p.parent.parent)
    assert rows==[dict(id="ledger",generation=1,revision=m.digest(package)[:12],state="Installed")]
    assert "/api/local-releases" not in {getattr(route,"path",None) for route in create_app(root,"ledger").routes}
    assert "/api/local-releases" in {getattr(route,"path",None) for route in create_app(root).routes}


def test_login_only_bound_to_current_generation(rig,monkeypatch):
    from engine import local_login
    root,p,path=rig
    package=plan(root)["package"]
    first=r.activate(path,[0,None],package,"demo",lambda:True)
    a=m.login_preview(root,"ledger","Test Reviewer")
    a["login"]=dict(port=9410)
    def simulate(root,commit,path,wid,review,active):
        assert active() and review=={"port":9410}
        return dict(port=9410,challenge="simulated")
    monkeypatch.setattr(local_login,"install",simulate)
    assert run(root,a)["service"]["challenge"]=="simulated"
    assert m.status(path,"ledger")["generation"]==1
    stale=m.login_preview(root,"ledger","Test Reviewer")
    stale["login"]=a["login"]
    other=dict(package,app=dict(package["app"],title="New title"))
    r.activate(path,[1,first["revision"]],other,"new",lambda:True)
    with pytest.raises(ValueError,match="release_changed"):
        run(root,stale)


IDEA=("Build a Workshop app. Track Name as text, Quantity as integer, Rate as money and optional Notes as notes. "
      "Quantity must be positive. Name must be unique. Calculate Total as Quantity times Rate. Print as Work order. Use midnight.")


def test_local_control_generation(rig):
    from engine.web_controller import run_action
    root,p,path=rig
    options=dict(workspace="ledger",operation="build",branches=[],idea=IDEA,port=None)
    review=run_action(root,"local-preview",options)
    assert not path.exists() and review["proposal"]["app"]["rules"]["unique"]==["name"]
    approved=dict(options,ticket=review["ticket"])
    with pytest.raises(ValueError,match="preview_changed"):
        run_action(root,"local-apply",dict(approved,idea=IDEA.replace("Rate","Price")))
    result=run_action(root,"local-apply",approved)
    assert result["status"]=="activated"
    record=run_action(root,"local-journal",dict(workspace="ledger"))["runs"][0]
    assert record["complete"] and all(step["execution"] for step in record["steps"])
    assert [step["agent"] for step in record["steps"]]==["Noah","Idris","Noah","Solomon","Moshe"]
    assert "idea" not in record and "package" not in record
    commit=result["integration"]["commit"]
    assert set(result["integration"]["parents"])=={"model","layout","frontend","backend"}
    assert "def create_app" in git(p,"show",commit+":app/runtime/service.py")
    git(p,"merge","--ff-only",commit)
    assert plan(root)["package"]["app"]==review["proposal"]["app"]
    with pytest.raises(ValueError):
        run_action(root,"local-apply",approved)
    assert run_action(root,"local-status",dict(workspace="ledger"))["generation"]==1
    other=p.parents[1]/"copy"
    git(p,"worktree","add","-b","rig/thread/label",str(other),"main")
    (other/"app/fields/name.json").write_text(field("Client"))
    git(other,"commit","-am","rename label")
    repair=plan(root,"label")
    assert "app/runtime/model.py" in repair["package"]["regenerated"]
    merged=run(root,repair)["integration"]["commit"]
    assert git(p,"merge-base",merged,"rig/thread/label")==git(other,"rev-parse","HEAD")
    assert "Client" in git(p,"show",merged+":app/runtime/model.py")


def test_property_integration_preserves_both_parents(rig):
    root,p,path=rig
    for i,edit in enumerate([dict(label="Customer"),dict(kind="notes")]):
        other=p.parents[1]/str(i)
        git(p,"worktree","add","-b","rig/thread/t"+str(i),str(other),"main")
        (other/"app/fields/name.json").write_text(field(**edit))
        git(other,"commit","-am","edit")
    a=plan(root,"t0","t1")
    assert a["package"]["combined"]==["app/fields/name.json"]
    head=run(root,a)["integration"]["commit"]
    assert json.loads(git(p,"show",head+":app/fields/name.json"))==json.loads(field("Customer","notes"))
    for branch in a["package"]["tips"].values():
        assert git(p,"merge-base",head,branch)==branch


def test_code_integration_merges_independent_functions(rig):
    root,p,path=rig
    src="def read():\n    return 1\n\ndef write():\n    return 2\n"
    (p/"src").mkdir()
    (p/"src/api.py").write_text(src)
    git(p,"add","src")
    git(p,"commit","-m","baseline")
    branches=[]
    for n,v in (("one","1"),("two","2")):
        branch="rig/thread/code-"+n
        branches.append(branch)
        folder=p.parents[1]/("code-"+n)
        git(p,"worktree","add","-b",branch,str(folder),"main")
        (folder/"src/api.py").write_text(src.replace(v,v+v))
        (folder/("src/"+n+".js")).write_text("// other edit")
        git(folder,"add",".")
        git(folder,"commit","-m","change")
    goal=m.preview(root,"ledger",branches,"Test Reviewer",code=True)
    result=run(root,goal)
    head=result["integration"]["commit"]
    assert git(p,"show",head+":src/api.py")==src.replace("1","11").replace("2","22").strip()
    assert git(p,"show",head+":src/one.js")=="// other edit"
    assert not result["release_approved"] and not path.exists()
    for change in [src.replace("read","get"),src.replace("1","5"),"import os\n"+src]:
        with pytest.raises(ValueError,match="conflict"):
            m.blueprint.combine_functions(src,src.replace("1","3"),change,"conflict")


def test_business_constraints_and_migration(tmp_path):
    from engine.local_domain import interpret
    from engine.local_blueprint import compile_spec
    path=tmp_path.resolve()/"local"/"records.sqlite3"
    def package(text,**rules):
        spec=interpret(text)
        spec["rules"].update(rules)
        return compile_spec(spec,{},"test")
    def activate(previous,data,key,rollback=False):
        return r.activate(path,previous,data,key,lambda:True,rollback=rollback)["revision"]
    def insert(rev,app,**values):
        with r.database(path,write=True) as db:
            row=r.values(app,values)
            key=db.execute("INSERT INTO entries(rev,body) VALUES(?,?)",(rev,json.dumps(row))).lastrowid
            r.domain.index(db,rev,app,key,row)
    first=package("Build a Contacts app. Track Name as text. Name must be unique.")
    v1=activate([0,None],first,"one")
    for name in ("Ada","David"):
        insert(v1,first["app"],name=name)
    with pytest.raises(ValueError,match="unique_constraint_conflict"):
        insert(v1,first["app"],name=" Ada ")
    second=package(IDEA.replace("Name","Customer"),aliases={"customer":"name"},defaults={"quantity":"2","rate":"1.25"})
    rejected=package(IDEA+" Quantity must be unique.",defaults={"quantity":"1","rate":"0.25"})
    with pytest.raises(ValueError,match="migration_rejected_record_2"):
        activate([1,v1],rejected,"bad")
    v2=activate([1,v1],second,"two")
    with r.database(path) as db:
        assert json.loads(db.execute("SELECT body FROM app_views WHERE rev=? AND entry=1",(v2,)).fetchone()[0])==dict(
            customer="Ada",rate="1.25",quantity="2",notes="",total="2.50")
        assert json.loads(db.execute("SELECT body FROM entries WHERE id=1").fetchone()[0])==dict(name="Ada")
    with pytest.raises(ValueError,match="positive_required"):
        insert(v2,second["app"],customer="Tom",quantity="0",rate="1.25",notes="")
    insert(v2,second["app"],customer="Tom",quantity="3",rate="1.25",notes="")
    assert activate([2,v2],first,"three",rollback=True)==v1
    with r.database(path) as db:
        assert json.loads(db.execute("SELECT body FROM app_views WHERE rev=? AND entry=3",(v1,)).fetchone()[0])==dict(name="Tom")
        assert db.execute("SELECT COUNT(*) FROM entries").fetchone()==(3,)


def test_description_requires_explicit_meaning():
    from engine.local_domain import interpret
    from engine.local_blueprint import compile_spec, verify_output
    for bad in (IDEA+" Email a copy.",IDEA.replace("integer","number"),IDEA.replace("times","plus"),
                IDEA.replace("Quantity must","Notes must"),IDEA+" Use bronze."):
        with pytest.raises(ValueError):
            compile_spec(interpret(bad),{},"test")
    good=compile_spec(interpret(IDEA),{},"test")
    with pytest.raises(ValueError,match="derived_artifact_changed"):
        verify_output(good["app"],{**good["files"],"app/runtime/model.py":"0"*40})


def test_two_generated_branches_rebuild_union_and_refuse_drift(rig):
    from engine.local_domain import interpret
    root,p,path=rig
    def write(folder,idea,old):
        edits=m.blueprint.compile_spec(interpret(idea),old,"test")
        for k,content in edits["changes"].items():
            (folder/k).parent.mkdir(parents=True,exist_ok=True)
            (folder/k).write_bytes(content.encode())
        git(folder,"add","app")
        git(folder,"commit","-m","build")
        return edits["files"]
    base="Build a Test app. Track Name as text."
    files=write(p,base,{})
    for b,f in [("alpha","Cost as money"),("beta","Quantity as integer")]:
        folder=p.parents[1]/b
        git(p,"worktree","add","-b","rig/thread/"+b,str(folder),"main")
        write(folder,base+" Track "+f+".",files)
    preview=plan(root,"beta","alpha")["package"]
    assert preview["app"]["order"]==["name","cost","quantity"]
    assert "app/runtime/model.py" in preview["regenerated"]
    (folder/"app/runtime/model.py").write_text("raise Exception()")
    git(folder,"commit","-am","drift")
    with pytest.raises(ValueError,match="derived_artifact_changed"):
        plan(root,"alpha","beta")


def test_local_controls_auth_expiry_and_scope(rig):
    import asyncio
    import httpx
    from fastapi import FastAPI
    from engine.web_controller import install
    root,p,path=rig
    app=FastAPI()
    install(app,root,"temporary",9312)
    host="http://127.0.0.1:9312"
    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url=host) as c:
            body=dict(workspace="ledger",operation="build",branches=[],idea=IDEA,port=None)
            url="/api/control/local-preview"
            assert (await c.post(url,json=body)).status_code==403
            c.headers["Authorization"]="Bearer temporary"
            c.headers["Origin"]="http://untrusted.invalid"
            assert (await c.post(url,json=body)).status_code==403
            c.headers["Origin"]=host
            assert (await c.post(url,json=dict(body,command="anything"))).status_code==409
            assert (await c.post(url,json=dict(body,workspace="../ledger"))).status_code==409
            assert (await c.post(url,json=dict(body,idea=IDEA+" Email it."))).json()["detail"]=="clarify_unsupported_sentence_8"
            ticket=(await c.post(url,json=body)).json()["ticket"]
            ticket["expires_at"]="2000-01-01T00:00:00+00:00"
            assert (await c.post("/api/control/local-apply",json=dict(body,ticket=ticket))).json()["detail"]=="expired_local_ticket"
            assert not path.exists()
    asyncio.run(exercise())


def test_explicit_tested_project_fast_forward(rig):
    from engine.web_controller import run_action
    root,p,path=rig
    options=dict(workspace="ledger",operation="build",branches=[],idea=IDEA,port=None,advance=True)
    preview=run_action(root,"local-preview",options)
    before=git(p,"rev-parse","HEAD")
    approved=dict(options,ticket=preview["ticket"])
    with pytest.raises(ValueError,match="preview_changed"):
        run_action(root,"local-apply",dict(approved,advance=False))
    assert git(p,"rev-parse","HEAD")==before and not path.exists()
    result=run_action(root,"local-apply",approved)
    assert result["main_changed"] and git(p,"rev-parse","HEAD")==result["integration"]["commit"]!=before
    assert git(p,"status","--porcelain")==""
    assert m.journal(root,"ledger")["runs"][0]["steps"][-1]["phase"]=="advance_main"


def test_registered_schedule_release(rig):
    root,p,path=rig
    # Reuse the existing project fixture without its sample records definition.
    git(p,"rm","-r","app")
    git(p,"commit","-m","empty project")
    idea="Build an Equipment Desk app. Schedule equipment reservations. Use midnight. Print a Booking slip."
    proposal=m.preview(root,"ledger",[],"Test Reviewer",build=True,idea=idea)
    with pytest.raises(ValueError,match="goal_changed"):
        m.execute(root,proposal,"0"*64)
    assert not path.exists()
    result=run(root,proposal)
    receipts=result["receipts"]
    assert receipts["check_local"]["result"]["checks"]["overlap_rejected"] is True
    assert receipts["assess_local"]["result"]["scope"]=="equipment-v1"
    assert set(result["integration"]["parents"])=={"layout","model","frontend","backend"}
    assert result["provider_invocations"]==0 and not result["main_changed"]
    assert m.status(path,"ledger")["source"]==result["integration"]["commit"]
    with pytest.raises(ValueError,match="already_started"):
        run(root,proposal)

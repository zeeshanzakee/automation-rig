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

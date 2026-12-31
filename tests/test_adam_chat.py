"""Patch 26 private state, gateway and retrieval regression. No external calls."""
import json
import pytest
from engine import adam_chat as chat
from engine import adam_rag as rag
from engine.structured_host import ROOT
from engine.model_routing import Model
from engine.permissions import PermissionDecision
from engine.knowledge.indexer import Source

pytestmark=pytest.mark.integration


class Adapter:
    def __init__(self,**kw):
        pass

    def invoke(self,payload,**kwargs):
        return {"output":dict(reply="Which dates?",summary="Dates outstanding.",citations=[],
                              consult="Mary",brief="Build a Diary app. Track Day as date."),
                "usage":{"input_tokens":9000,"output_tokens":120,"billing_type":"subscription"}}


@pytest.fixture
def fixture(tmp_path,monkeypatch):
    host=chat.host
    state=tmp_path.resolve()/"private"
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR",str(state))
    (state/"state").mkdir(mode=0o700,parents=True)
    db=state/"state/rig.db"
    host.ExecutionStateStore(db)
    host.ApprovalStore(db.parent/"approvals.db")
    monkeypatch.setattr(chat.n,"verify_checkout",lambda *a:True)
    monkeypatch.setattr(chat.n,"git_text",lambda *a:"a"*40)
    monkeypatch.setattr(host,"_environment",lambda root:(state.parent/"auth","/usr/bin/false"))
    monkeypatch.setattr(host,"_inventory",lambda root:Model("luna","openai","subscription-default","cli",
                        "subscription",("interpret",),16384,8192,300,True,True))
    monkeypatch.setattr(host,"CodexCLIAdapter",Adapter)
    from engine.runtime_paths import runtime_grant_path
    grants=runtime_grant_path(ROOT)
    grants.parent.mkdir(parents=True,exist_ok=True)
    grants.write_text(json.dumps(dict(version="1.0.0",grants=[],authorization=dict(
        authorizing_party="human_operator",authorized_on="2026-12-29",authorization_record="fixture",
        purpose="Temporary conversation test",exclusions=["writes"]))))
    grants.chmod(0o600)
    monkeypatch.setattr(chat,"documents",lambda root,wid:[])
    return lambda action,**args:chat.control(ROOT,action,dict(workspace="alpha",**args))


def open_chat(call):
    preview=call("preview")
    assert preview["provider_invocations"]==0
    return call("open",ticket=preview["ticket"])["session_id"]


def test_registered_conversation_and_resume(fixture):
    call=fixture
    sid=open_chat(call)
    first=call("send",session_id=sid,turn=1,message="/remember I need a diary")
    assert first["provider_invocations"]==1 and first["entry"]["consult"]=="Mary"
    assert first["entry"]["brief"]
    assert call("history")["messages"]==[first["entry"]]
    assert not chat.history(ROOT,"beta")
    with pytest.raises(ValueError,match="reserved"):
        call("send",session_id=sid,turn=1,message="retry")
    second=call("send",session_id=sid,turn=2,message="diary")
    assert second["entry"]["retrieval"]=="keyword"
    assert "I need a diary" in str(chat.memory(call("history")["messages"]))
    assert call("send",session_id=sid,turn=3,message="/review")["provider_invocations"]==0
    call("stop",session_id=sid)
    with pytest.raises(ValueError,match="revoked"):
        call("send",session_id=sid,turn=3,message="continue")
    assert len(call("history")["messages"])==2


def test_limits_and_preview_binding(fixture):
    pre=fixture("preview")
    with pytest.raises(ValueError,match="preview_changed"):
        fixture("open",ticket=dict(pre["ticket"],digest="0"*64))
    sid=open_chat(fixture)
    for number,message in [(1,"password=private"),(2,"premature"),(13,"above cap"),(0,"invalid")]:
        with pytest.raises(ValueError):
            fixture("send",session_id=sid,turn=number,message=message)
    assert fixture("history")["messages"]==[]


def test_decline_missing_grants_and_drift(fixture,monkeypatch):
    sid=open_chat(fixture)
    monkeypatch.setattr(chat,"documents",lambda root,wid:[Source("new",wid,"ref","changed")])
    with pytest.raises(ValueError,match="sources_changed"):
        fixture("send",session_id=sid,turn=1,message="tell me")


def test_scoped_retrieval(monkeypatch):
    rows=[Source("REF","alpha","p","fix a tire"),Source("SECRET","other","o","a puncture")]
    calls=[]
    def search(scope,sources,text,active):
        calls.append(text)
        return dict(ids=[["REF","stale"]],metadatas=[[dict(source_id="REF",scope="alpha",
                     source_ref="p",source_hash=rag.sha("fix a tire")),{}]])
    monkeypatch.setattr(rag,"semantic",search)
    def get(text,allow=True):
        return rag.lookup("alpha",rows,text,lambda *a:PermissionDecision(allow,"allowed" if allow else "denied"),lambda:True)
    assert get("REF")["mode"]=="exact" and get("tire")["mode"]=="keyword" and not calls
    assert get("puncture",False)["degraded"] and not calls
    assert [m["source_id"] for m in get("puncture")["matches"]]==["REF"]
    assert calls==["puncture"]


def test_index_sync_scope_and_deletion(monkeypatch):
    snapshots=[]
    class Collection:
        def __init__(self):
            self.data={}
        def count(self):
            return len(self.data)
        def get(self,include):
            return dict(ids=list(self.data),metadatas=list(self.data.values()))
        def upsert(self,ids,embeddings,metadatas):
            assert len(ids)==len(embeddings)
            self.data.update(zip(ids,metadatas))
        def delete(self,ids):
            for k in ids:
                del self.data[k]
        def query(self,**kw):
            return dict(ids=[list(self.data)],metadatas=[list(self.data.values())])
        def get_or_create_collection(self,name,metadata,embedding_function):
            self.metadata=metadata
            return self
    coll=Collection()
    def encode(texts):
        snapshots.append(texts)
        return [[1.0]]*len(texts)
    monkeypatch.setattr(rag,"client",lambda:coll)
    monkeypatch.setattr(rag,"encoder",lambda:("example",encode))
    rows=[Source("a","alpha","x","car"),Source("b","alpha","y","truck"),Source("c","beta","z","private")]
    def lookup():
        return rag.lookup("alpha",rows,"vehicle",lambda *a:PermissionDecision(True,"allowed"),lambda:True)
    assert lookup()["mode"]=="semantic" and snapshots[-1]==["car","truck","vehicle"]
    rows.pop(0)
    assert len(lookup()["matches"])==1 and snapshots[-1]==["vehicle"] and set(coll.data)=={"b"}
    monkeypatch.setattr(rag,"client",lambda:1/0)
    assert lookup()["degraded"]


def test_probe_cleanup(monkeypatch):
    deleted=[]
    class Probe:
        def create_collection(self,**kw):
            return self
        def delete_collection(self,name):
            deleted.append(name)
        def upsert(self,**kw):
            pass
        def query(self,**kw):
            return {"ids":[["food"]]}
    monkeypatch.setattr(rag,"encoder",lambda:("fp",lambda texts:[[1.]]*3))
    monkeypatch.setattr(rag,"client",Probe)
    with pytest.raises(ValueError,match="semantic_probe_failed"):
        rag.check()
    assert len(deleted)==1 and deleted[0].startswith("adam_probe_")


def test_interrupted_turn_no_retry(fixture,monkeypatch):
    sid=open_chat(fixture)
    monkeypatch.setattr(chat.host,"execute",lambda *a,**kw:{"status":"failed"})
    with pytest.raises(ValueError,match="provider_or_budget_blocked"):
        fixture("send",session_id=sid,turn=1,message="Hello")
    assert fixture("history")["sessions"][0]["paused"]
    with pytest.raises(ValueError,match="previous_turn_incomplete"):
        fixture("send",session_id=sid,turn=2,message="Again")


def test_install_is_staged_and_repeatable(tmp_path,monkeypatch):
    from types import SimpleNamespace
    private=tmp_path/"state"
    model=tmp_path/"runtime"/"model"
    calls=[]
    monkeypatch.setattr(rag,"paths",lambda:(private,model))
    monkeypatch.setattr(rag,"sys",SimpleNamespace(platform="darwin",version_info=(3,12)))
    monkeypatch.setattr(rag,"os",SimpleNamespace(uname=lambda:SimpleNamespace(machine="arm64"),getuid=lambda:501))
    class Builder:
        def create(self,target):
            (target/"bin").mkdir(parents=True)
            (target/"bin/python").touch()
    monkeypatch.setattr(rag.venv,"EnvBuilder",lambda **kw:Builder())
    def run(argv,**kw):
        calls.append(argv)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(rag.subprocess,"run",run)
    def simulate(action,folder,inputs):
        if action=="download":
            folder.mkdir()
            (folder/"example").write_text("verified")
        else:
            assert (folder/"example").read_text()=="verified"
    monkeypatch.setattr(rag,"worker",simulate)
    monkeypatch.setattr(rag,"fingerprint",lambda p:(p/"example").read_text())
    monkeypatch.setattr(rag,"check",lambda:True)
    assert rag.provision() and rag.provision()
    assert len([a for a in calls if "install" in a])==1
    (model/"example").write_text("changed")
    with pytest.raises(ValueError,match="embedding_install_changed"):
        rag.provision()


def test_unrecognised_citation_rejected(fixture,monkeypatch):
    sid=open_chat(fixture)
    original=Adapter.invoke
    def invoke(*a,**kw):
        result=original(*a,**kw)
        result["output"]["citations"]=["other-workspace"]
        return result
    monkeypatch.setattr(Adapter,"invoke",invoke)
    with pytest.raises(ValueError,match="unknown_citation"):
        fixture("send",session_id=sid,turn=1,message="Source?")
    assert not fixture("history")["messages"]


@pytest.mark.parametrize("who",list(chat.ROLES))
def test_direct_consult(fixture,who,monkeypatch):
    sid=open_chat(fixture)
    original=Adapter.invoke
    calls=[]
    def capture(self,payload,**kw):
        calls.append(payload["reason"].split()[2].rstrip(",").lower())
        return original(self,payload,**kw)
    monkeypatch.setattr(Adapter,"invoke",capture)
    if who=="Aharon":
        with pytest.raises(ValueError,match="chat_route_unavailable"):
            fixture("send",session_id=sid,turn=1,message="@Aharon next?")
        assert not calls
        return
    entry=fixture("send",session_id=sid,turn=1,message="@"+who+" next?")["entry"]
    assert entry["speaker"]==who and calls==[who.lower()]


def test_thread_isolation(fixture):
    def one(action,**kwargs):
        return fixture(action,thread="orders",**kwargs)
    sid=open_chat(one)
    one("send",session_id=sid,turn=1,message="hello")
    assert fixture("history")["messages"]==[]
    assert fixture("list")["threads"][0]["thread"]=="orders"
    with pytest.raises((ValueError,OSError)):
        fixture("send",session_id=sid,turn=2,message="leak")
    with pytest.raises(ValueError,match="invalid_thread_name"):
        fixture("history",thread="../outside")
    with pytest.raises(ValueError,match="unknown_specialist"):
        one("send",session_id=sid,turn=2,message="@Someone hello")


def test_one_authorised_draft_correction(fixture,monkeypatch):
    sid=open_chat(fixture)
    original=Adapter.invoke
    calls=[]
    def invoke(*args,**kw):
        calls.append(1)
        result=original(*args,**kw)
        if len(calls)==1:
            result["output"]["brief"]="Build this invalid app."
        return result
    monkeypatch.setattr(Adapter,"invoke",invoke)
    result=fixture("send",session_id=sid,turn=1,message="I want a diary app",repair=True)
    assert result["entry"]["brief_issue"] and not result["entry"]["brief"]
    assert result["turn"]==2 and len(calls)==result["provider_invocations"]==2
    assert result["correction"]["speaker"]=="Idris" and result["correction"]["brief"]


def test_owner_stream(fixture):
    import asyncio
    from fastapi import FastAPI
    import httpx
    from engine.web_controller import install
    app=FastAPI()
    install(app,ROOT,"sample",9103)
    url="http://127.0.0.1:9103"
    async def exercise():
        async with httpx.AsyncClient(base_url=url,transport=httpx.ASGITransport(app=app)) as client:
            endpoint="/api/control/chat-stream"
            body=dict(workspace="alpha",session_id=open_chat(fixture),turn=1,message="@Noah check it")
            assert (await client.post(endpoint,json=body)).status_code==403
            client.headers.update({"Origin":url,"Authorization":"Bearer sample"})
            response=await client.post(endpoint,json=body)
            assert response.headers["cache-control"]=="no-store"
            assert "Thinking" in response.text and "event: result" in response.text and "Noah" in response.text
            assert "sample" not in response.text
            assert "event: blocked" in (await client.post(endpoint,json=body)).text
    asyncio.run(exercise())


def test_explicit_turn_allowance_and_same_thread_renewal(fixture):
    preview=fixture("preview",calls=1,hours=1)
    assert preview["max_invocations"]==1
    with pytest.raises(ValueError,match="preview_changed"):
        fixture("open",ticket={**preview["ticket"],"calls":2})
    sid=fixture("open",ticket=preview["ticket"])["session_id"]
    first=fixture("send",session_id=sid,turn=1,message="Review this delivery")
    with pytest.raises(ValueError,match="turn_budget_exhausted"):
        fixture("send",session_id=sid,turn=2,message="Repeat")
    new=fixture("preview",calls=2,hours=2)
    assert fixture("open",ticket=new["ticket"])["session_id"]!=sid
    assert fixture("history")["messages"]==[first["entry"]]


@pytest.mark.parametrize("key,value",[("hours",49),("hours",True),("calls",13),("calls",0),("calls",1.5)])
def test_invalid_allowance_is_rejected(fixture,key,value):
    with pytest.raises(ValueError,match="invalid_chat"):
        fixture("preview",**{key:value})


def test_solomon_incident_through_registered_consultation(fixture):
    from engine.intervention import native_diagnostic
    question=native_diagnostic(dict(status="interrupted",active_task_id="RIG-0020.11",
                                    failure=dict(stage="quality")))["draft"]
    result=fixture("send",session_id=open_chat(fixture),turn=1,message=question)
    assert result["provider_invocations"]==1
    assert result["entry"]["speaker"]=="Solomon"


def test_progressive_turn_and_source_reapproval(fixture, monkeypatch):
    # Run the registered Mary path through the real host and budget store.
    criteria = ["Observed target %d " % i + "ø" * 140 for i in range(8)]
    row = dict(id="RIG-0024.24", title="Local policy", status="proposed",
               acceptance_criteria=criteria, exclusions=["private external writes"])
    rows = [chat.context.project(row, "alpha", "backlog.json#20.24", "a"*64, chat.safe)]
    monkeypatch.setattr(chat, "documents", lambda root,wid: rows.copy())
    monkeypatch.setattr(chat.rag, "lookup", lambda *args: pytest.fail("semantic fallback"))
    captured = []
    original = Adapter.invoke
    def invoke(self,payload,**kw):
        captured.append(payload)
        result = original(self,payload,**kw)
        result["output"]["citations"] = [rows[0].source_ref]
        return result
    monkeypatch.setattr(Adapter,"invoke",invoke)
    sid = open_chat(fixture)
    message = "@Mary show me the acceptance criteria for RIG-0024.24."
    result = fixture("send",session_id=sid,turn=1,message=message)
    assert len(captured) == result["provider_invocations"] == 1
    source, = captured[0]["input"]["sources"]
    assert json.loads(source["text"])["included"]["acceptance_criteria"] == criteria
    ticket = chat.read_ticket(ROOT, "alpha", sid)
    req = chat.host.private_json(chat.turn_dir(ROOT,ticket,1)/"request.json")
    assert req["excerpts"][0]["excerpt_sha256"] == chat.rag.sha(source["text"])
    assert req["local_metrics"]["cli_with_schema_bytes"] <= 16384
    assert req["input"] == captured[0]["input"]
    with pytest.raises(ValueError,match="source_unavailable"):
        fixture("send",session_id=sid,turn=2,message="RIG-0024.2")
    old = rows[0]
    row["exclusions"][0] = "changed since preview"
    rows[0] = chat.context.project(row,"alpha",old.source_ref,old.document_hash,chat.safe)
    assert old.text == rows[0].text and old.record_hash != rows[0].record_hash
    with pytest.raises(ValueError,match="sources_changed"):
        fixture("send",session_id=sid,turn=2,message=message)
    assert len(captured) == 1


def test_progressive_provenance_tampering_stops_registered_turn(fixture,monkeypatch):
    sid = open_chat(fixture)
    original = chat.host.execute
    def tamper(plan, *, root):
        path = chat.session_dir(root, "alpha", sid)/"turn-01/request.json"
        value = json.loads(path.read_bytes())
        value["projection"] = "unreviewed"
        path.write_text(json.dumps(value))
        return original(plan,root=root)
    monkeypatch.setattr(chat.host,"execute",tamper)
    monkeypatch.setattr(Adapter,"invoke",lambda *args,**kw:pytest.fail("tampered request"))
    with pytest.raises(ValueError,match="chat_source_changed"):
        fixture("send",session_id=sid,turn=1,message="Hello")


def test_progressive_vector_batch_revocation(monkeypatch):
    writes=[]
    class Collection:
        def get_or_create_collection(self,**kw):
            self.metadata=kw["metadata"]
            return self
        def count(self):
            return 0
        def get(self,**kw):
            return dict(ids=[],metadatas=[])
        def upsert(self,**kw):
            writes.append(len(kw["ids"]))
    monkeypatch.setattr(rag,"client",Collection)
    monkeypatch.setattr(rag,"encoder",lambda:("fp",lambda items:[[1.0]]*len(items)))
    rows=[Source(f"ref-{i}","alpha",str(i),"item") for i in range(65)]
    def permitted(action,scope):
        assert action=="vector.read" and scope=={"resource":"vector_collection","scope":"alpha"}
        return PermissionDecision(not writes,"allowed" if not writes else "explicit_deny")
    assert rag.lookup("alpha",rows,"vehicle",permitted,lambda:True)["degraded"]
    assert writes == [64]


def test_explicit_revocable_turn_bound_cursor(fixture,monkeypatch):
    criteria=[f"Requirement {i} " + "Λ"*390 for i in range(21)]
    record={"id":"RIG-0024.24","acceptance_criteria":criteria}
    rows=[chat.context.project(record,"alpha","backlog.json#20.24","a"*64,chat.safe)]
    monkeypatch.setattr(chat,"documents",lambda root,wid:rows.copy())
    monkeypatch.setattr(chat.rag,"lookup",lambda *a:pytest.fail("unexpected vector call"))
    sid=open_chat(fixture)
    ticket=chat.read_ticket(ROOT,"alpha",sid)
    def ask(i,text,session=sid):
        return fixture("send",session_id=session,turn=i,message=text)["entry"]
    entry=ask(1,"@Mary RIG-0024.24 criteria")
    first=next(iter(entry["criteria_pages"]))
    for cmd in ("@Mary /more "+("0"*64),"@Mary /more ../other","@Noah /more "+first):
        with pytest.raises(ValueError,match="invalid_criteria_cursor"):
            ask(2,cmd)
    original=rows[0]
    from dataclasses import replace
    rows[0]=replace(original,document_hash="b"*64)
    with pytest.raises(ValueError,match="invalid_criteria_cursor|sources_changed|source_changed"):
        ask(2,"@Mary /more "+first)
    rows[0]=original
    another=open_chat(fixture)
    with pytest.raises(ValueError,match="invalid_criteria_cursor"):
        ask(1,"@Mary /more "+first,another)
    restored=[]
    turn=1
    while True:
        req=chat.host.private_json(chat.turn_dir(ROOT,ticket,turn)/"request.json")
        assert first not in str(req["input"])
        restored.extend(json.loads(req["input"]["sources"][0]["text"])["included"]["acceptance_criteria"])
        if "criteria_pages" not in entry:
            break
        turn+=1
        cmd="@Mary /more "+next(iter(entry["criteria_pages"]))
        entry=ask(turn,cmd)
    assert restored==criteria and turn>2
    with pytest.raises(ValueError,match="invalid_criteria_cursor"):
        ask(turn+1,"@Mary /more "+first)
    fixture("stop",session_id=sid)
    with pytest.raises(ValueError,match="revoked"):
        ask(turn+1,"@Mary /more "+first)


def test_machine_policy_caps_conversation_and_revokes_stale_turn(fixture):
    from engine import machine_policy
    def apply(action,updates):
        preview=machine_policy.change(ROOT,action,updates)
        machine_policy.change(ROOT,action,updates,preview["digest"])
    apply("setup",{"session_seconds":900,"reserve_seconds":60,"agents":{"mary":119}})
    before=chat.n.now()
    pre=fixture("preview")
    duration=(chat.host.datetime.fromisoformat(pre["ticket"]["expires_at"])-before).total_seconds()
    assert 900<=duration<910
    sid=fixture("open",ticket=pre["ticket"])["session_id"]
    with pytest.raises(ValueError,match="machine_invocation_timeout_exceeded"):
        fixture("send",session_id=sid,turn=1,message="@Mary Hello")
    assert fixture("history")["messages"]==[]
    apply("set",{"agents":{"mary":140}})
    with pytest.raises(ValueError,match="chat_source_changed"):
        fixture("send",session_id=sid,turn=1,message="@Mary Hello")
    sid=open_chat(fixture)
    assert fixture("send",session_id=sid,turn=1,message="@Mary Hello")["provider_invocations"]==1


def test_local_intent_uses_one_shared_turn_and_never_remote(fixture,monkeypatch):
    from engine import local_intent
    from engine.session_usage import report
    monkeypatch.setattr(local_intent,"descriptor",lambda: {"model":local_intent.MODEL,"max_seconds":90,"max_bytes":480})
    calls=[]
    def encode(texts,timeout,route):
        calls.append(texts[0])
        assert 0<timeout<=90 and route["model"]==local_intent.MODEL
        def vec(first):
            return [1.,0.]+[0.]*382 if first else [0.,1.]+[0.]*382
        return [vec(True)]+[vec(x=="fix defect") for x in texts[1:]],117
    monkeypatch.setattr(local_intent,"encode",encode)
    monkeypatch.setattr(Adapter,"invoke",lambda *a,**kw:pytest.fail("remote fallback"))
    sid=open_chat(fixture)
    assert fixture("send",session_id=sid,turn=1,message="/intent fix defect")["provider_invocations"]==0
    result=fixture("send",session_id=sid,turn=2,message="/intent Repair this broken screen")
    assert result["entry"]["local_only"] and result["entry"]["suggested_intent"]=="defect"
    assert not result["entry"]["dispatch_authorised"] and calls==["Repair this broken screen"]
    with pytest.raises(ValueError,match="already_reserved"):
        fixture("send",session_id=sid,turn=2,message="/intent Try again please")
    assert report(ROOT,sid)["attempts"]==1


def test_minilm_null_tie_and_invalid_embeddings():
    from engine import local_intent
    rows=[[1.]+[0.]*383 for _ in range(1+len(local_intent.PROMPTS))]
    assert local_intent.rank(rows) is None
    rows[-1][0]=float("nan")
    with pytest.raises(ValueError):local_intent.rank(rows)


def test_local_intent_denied_without_reviewed_model(fixture,monkeypatch):
    from engine import local_intent
    monkeypatch.setattr(local_intent,"descriptor",lambda:None)
    monkeypatch.setattr(Adapter,"invoke",lambda *a,**kw:pytest.fail("remote fallback"))
    sid=open_chat(fixture)
    with pytest.raises(ValueError,match="local_intent_unavailable"):
        fixture("send",session_id=sid,turn=1,message="/intent Investigate this error")


def test_malformed_or_readdressed_intent_stays_private(fixture,monkeypatch):
    monkeypatch.setattr(Adapter,"invoke",lambda *a,**kw:pytest.fail("remote fallback"))
    sid=open_chat(fixture)
    for text in ("/intent","/Intent fix","@Mary /intent test","/remember /intent test"):
        with pytest.raises(ValueError,match="invalid_local_intent"):
            fixture("send",session_id=sid,turn=1,message=text)


def test_local_intent_denial_budget_and_no_clarification_dispatch(monkeypatch):
    from engine import local_intent as loc
    from engine.ai_gateway import AIGateway
    route = dict(model=loc.MODEL,max_seconds=90,max_bytes=480)
    monkeypatch.setattr(loc,"descriptor",lambda:route)
    events, calls = [], []
    def encode(values, timeout, descriptor):
        calls.append(values)
        return [[1.]+[0.]*383 for _ in values], 54
    monkeypatch.setattr(loc,"encode",encode)
    def invoke(deny=None,seconds=4,approve=True,record=True):
        gateway=AIGateway(capabilities={}, adapters={}, permission_check=lambda p,s:p!=deny,
                          approval_check=lambda *a:approve, usage_recorder=lambda e: events.append(e) or record)
        return gateway.invoke_local_intent(text="a choice", task_id="task", workspace="rig-build",
                                           session="session", route=route, seconds=seconds)
    for permission in loc.ACTIONS:
        assert invoke(deny=permission).status=="denied"
    for bad in (dict(seconds=0),dict(seconds=91),dict(approve=False),dict(record=False)):
        assert invoke(**bad).status=="denied"
    assert not calls
    result=invoke()
    assert result.status=="succeeded" and result.output=={"intent":None} and len(calls)==1
    assert result.invocation_count==1 and events[-1]["input_tokens"]==54
    assert "a choice" not in str(events)

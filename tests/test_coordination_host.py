from copy import deepcopy
from hashlib import sha256
import json
import pytest

from engine import coordination_host as host
from engine.coordination import VERSION, intelligence, replay
from engine.grants import GrantStore
from engine.state import ExecutionStateStore

INPUT = {"left":{"version":1},"right":{"version":1}}


def task(tid, actor="delivery", dependencies=(), **kw):
    return dict(id=tid, actor=actor, instance=actor+"-"+tid, skill="common.compare_artefacts",
                priority="P1", dependencies=list(dependencies), input_sha256=host.digest(INPUT),
                files_to_modify=["src/"+tid], resources=[], interfaces=[], worktree=[],
                references=[], compensation="none") | kw


def plan(*tasks, project="rig-build", workflow="acceptance"):
    return dict(owner="delivery", workflow=workflow, project=project, capacity=2,
                version=VERSION, tasks=list(tasks))


def prepare(p):
    values = {t['id']: INPUT for t in p["tasks"]}
    doc = host.preview(p, values)
    assert not doc["authority_issued"]
    permissions = tuple(dict(principal="delivery",workflow=p["workflow"],
                       workspace=s["source"] if s["resource"]=="coordination_export" else p["project"],
                       permission="backlog.read" if s["resource"]=="coordination_export" else "delivery.plan",
                       effect="allow",scope=s,validity={"expires_at":"2099-01-01T00:00:00Z"})
                       for s in doc["scopes"])
    return values, GrantStore({}, permissions)


def test_host_dispatches_registered_skills_once_with_exact_plan(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from pathlib import Path
    from threading import Barrier
    import time
    rendezvous = Barrier(2)
    roots = []
    reserve = ExecutionStateStore.workflow_admission

    @contextmanager
    def overlapping(store, key, policy, **kwargs):
        with reserve(store, key, policy, **kwargs) as (root, limit):
            assert limit == 2 and Path(root).parent == tmp_path.resolve()
            roots.append(root)
            if len(roots) <= 2:
                rendezvous.wait(timeout=45)
            yield root, limit

    monkeypatch.setattr(ExecutionStateStore, "workflow_admission", overlapping)
    store = ExecutionStateStore(tmp_path/"state.db")
    p = plan(task("first"), task("second", "requirements"), task("last", "quality", ["first","second"]))
    inputs, grants = prepare(p)
    with pytest.raises(PermissionError):
        host.run(p, inputs, store=store, grants=GrantStore({},()))
    first = host.run(p, inputs, store=store, grants=grants,
                     observe=lambda: {"slots": 2, "at": int(time.time())})
    assert len(set(roots)) == 3 and not any(Path(root).exists() for root in roots)
    assert first["states"] == {"first":"completed","second":"completed","last":"completed"}
    assert first["dispatched"] == 3
    assert host.run(p,inputs,store=store,grants=grants)["dispatched"] == 0
    audit = intelligence(store.database,"rig-build")
    assert audit["history"] and audit["bottlenecks"]
    assert "token" not in json.dumps(audit).lower()
    assert replay(store.database,"rig-build","acceptance","last")["history"][-1]["state"] == "completed"
    with pytest.raises(PermissionError):
        host.run(p | {"capacity":1}, inputs, store=store, grants=grants)
    with pytest.raises(ValueError):
        host.run(p, inputs | {"first":INPUT | {"extra":True}}, store=store, grants=grants)


def test_cross_project_exact_receipt_and_revocation(tmp_path, monkeypatch):
    monkeypatch.setattr(host,"discover",lambda root: [(root,{"id":"rig-build"}),(root,{"id":"beta"})])
    store = ExecutionStateStore(tmp_path/"state.db")
    p = plan(task("source"), project="beta")
    inputs, grants = prepare(p)
    assert host.run(p,inputs,store=store,grants=grants)["status"] == "completed"
    ref = dict(project="beta",workflow="acceptance",task="source",instance="delivery-source")
    ref["sha256"] = sha256(host.completion(store.database,ref)).hexdigest()
    q = plan(task("receiver", references=[ref]))
    values, perms = prepare(q)
    assert host.run(q,values,store=store,grants=GrantStore({},perms.grants[:-1]))["dispatched"] == 0
    assert host.run(q,values,store=store,grants=perms)["status"] == "completed"
    assert any(x["reason"]=="handover" for x in intelligence(store.database,"rig-build")["history"])
    other = plan(task("guessed",references=[ref | {"sha256":"0"*64}]),workflow="wrong")
    data, perm = prepare(other)
    assert host.run(other,data,store=store,grants=perm)["dispatched"] == 0


def test_khwarizmi_registered_signal_review_is_bounded_and_revocable(tmp_path,monkeypatch):
    store = ExecutionStateStore(tmp_path/"state.db")
    p = plan(task("one"),task("two"))
    inputs, grants = prepare(p)
    assert host.run(p,inputs,store=store,grants=grants,
                    observe=lambda:{"at":int(host.time.time()),"slots":0})["dispatched"]==0
    def permit(*scopes):
        return GrantStore({}, tuple(dict(principal="knowledge",workflow=host.ANALYSIS_FLOW,
            workspace="rig-build",permission="knowledge.read",scope=s,effect="allow",
            validity={"expires_at":"2099-01-01T00:00:00Z"}) for s in scopes))
    initial = host.review_scope("rig-build")
    preview = host.analyse("rig-build", store=store, grants=permit(initial), preview_only=True)
    auth = permit(initial, preview["analysis_scope"])
    result = host.analyse("rig-build", store=store, grants=auth)
    assert result["status"] == "reviewed" and result["signals"][0]["reason"] == "capacity"
    assert result["signals"][0]["events"] and result["provider_invocations"]==0
    assert not result["actions_authorised"] and "tokens" not in json.dumps(result)
    assert host.analyse("rig-build", store=store, grants=auth) == result
    with pytest.raises(PermissionError):
        host.analyse("rig-build", store=store, grants=permit())
    with pytest.raises(PermissionError):
        host.analyse("other",store=store,grants=auth)

"""Commissioning tests run against isolated projects and disposable owner state."""
from pathlib import Path
from datetime import timedelta
import json
import shutil

import pytest
from engine import di_owner as di, local_mac as m
from engine.web_controller import run_action

pytestmark=pytest.mark.integration


def test_private_credential_rotation_expiry_and_controller(monkeypatch,tmp_path):
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR",str(tmp_path.resolve()/"state"))
    root=di.ROOT
    a=di.issue(root,"a"*40,"dummy","node","codex")
    assert di.read(root,"a"*40)==a and di.read(root,"b"*40) is None
    b=di.issue(root,"a"*40,"dummy","node","codex")
    assert b["token"]!=a["token"]
    path=di.location(root)
    path.chmod(0o644)
    assert di.read(root,"a"*40) is None
    path.chmod(0o600)
    after=di.now()+timedelta(hours=49)
    monkeypatch.setattr(di,"now",lambda:after)
    assert di.read(root,"a"*40) is None


def test_new_application(tmp_path,monkeypatch):
    from tools.workspace import provision
    root=tmp_path.resolve()/"repo"
    for name in ("engine","agents","contracts","tools","skills","templates","config","workflows"):
        shutil.copytree(di.ROOT/name,root/name,ignore=shutil.ignore_patterns("__pycache__"))
    (root/"projects").mkdir()
    (root/"rig-build/architecture").mkdir(parents=True)
    shutil.copyfile(di.ROOT/"rig-build/architecture/permission-vocabulary.json",root/"rig-build/architecture/permission-vocabulary.json")
    state=tmp_path.resolve()/"state"
    (state/"state").mkdir(parents=True,mode=0o700)
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR",str(state))
    monkeypatch.setattr(provision,"ROOT",root)
    monkeypatch.setattr("engine.dispatch.ROOT",root)
    monkeypatch.setattr("engine.workflow.ROOT",root)
    monkeypatch.setattr(m.n,"verify_checkout",lambda *a:True)
    original=m.n.git_text
    monkeypatch.setattr(m.n,"git_text",lambda path,*args,**kw:"a"*40 if path==root else original(path,*args,**kw))
    monkeypatch.setattr(m.n.LazyGrantStore,"grant_sets_for",lambda *a,**kw:{k:[] for k in ("agent","workflow","workspace")})
    m.n.ExecutionStateStore(state/"state/rig.db")
    m.n.ApprovalStore(state/"state/approvals.db")
    body=dict(workspace="paper-orders",operation="create",branches=[],port=None,advance=True,
        idea="Build an Orders app. Track Item as text and Amount as money. Print as Invoice.")
    ticket=run_action(root,"local-preview",body)["ticket"]
    p=root/"projects/paper-orders"
    assert not p.exists()
    with pytest.raises(ValueError,match="preview_changed"):
        run_action(root,"local-apply",dict(body,ticket=ticket,advance=False))
    result=run_action(root,"local-apply",dict(body,ticket=ticket))
    assert result["status"]=="activated" and result["main_changed"]
    assert original(p,"rev-parse","HEAD")==result["integration"]["commit"]
    assert not original(p,"status","--porcelain")
    assert (p/"app/runtime/model.py").is_file()
    assert m.journal(root,"paper-orders")["runs"][0]["complete"]
    with pytest.raises(ValueError,match="new_workspace_required"):
        run_action(root,"local-apply",dict(body,ticket=ticket))


def test_supervisor_reopens_only_current_authority(tmp_path,monkeypatch):
    import os
    import sys
    root=tmp_path.resolve()/"controller"
    root.mkdir()
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR",str(root.parent/"state"))
    for name in ("PATH","RIG_CODEX_AUTH_HOME","RIG_CODEX_NODE_EXECUTABLE"):
        monkeypatch.setenv(name,os.environ.get(name,""))
    commit=["a"*40]
    monkeypatch.setattr(m.n,"git_text",lambda *a:commit[0])
    service=di.supervised(root)
    assert service() is None
    def enable():
        return di.issue(root,commit[0],root/"auth",sys.executable,sys.executable)["token"]
    first=enable()
    assert service()==first==di.supervised(root)()
    rotated=enable()
    assert rotated!=first and service()==rotated
    commit[0]="b"*40
    assert service() is None and di.supervised(root)() is None
    new=enable()
    assert service() is None and di.supervised(root)()==new
    di.location(root).unlink()
    assert di.supervised(root)() is None

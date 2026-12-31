"""Host fixtures only. No launch, credentials, network or grants."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path

import pytest

from engine import machine_policy as policy

pytestmark = pytest.mark.skipif(os.name!="posix",reason="POSIX private state required")
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def state(tmp_path,monkeypatch):
    dest = tmp_path.resolve()/"state"
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR",str(dest))
    for key in (policy.AUTH,policy.NODE):
        monkeypatch.delenv(key,raising=False)
    return dest


def save(action,updates=None):
    review = policy.change(ROOT,action,updates)
    assert review["status"]=="review_required" and review["authority_issued"] is False
    return policy.change(ROOT,action,updates,review["digest"])


def test_revision_review_restart_and_rollback(state,capsys):
    assert policy.inspect()["credential"]=="not_configured"
    assert policy.main(["validate"])==2
    capsys.readouterr()
    args=["setup","--agent","idris","180","--task","RIG-0002.6","90","--model","subscription-default","220"]
    assert policy.main(args)==0
    digest=json.loads(capsys.readouterr().out)["digest"]
    assert not state.exists()
    assert policy.main(args+["--confirm",digest])==0
    assert policy.resolve()["revision"]==1
    assert policy.main(["validate"])==0
    path=policy._location(ROOT)
    assert path.stat().st_mode & 0o077==0
    first=policy.resolve()
    stale=policy.change(ROOT,"set",{"default_seconds":200})
    save("set",{"session_seconds":900})
    with pytest.raises(ValueError,match="reviewed_settings_changed"):
        policy.change(ROOT,"set",{"default_seconds":200},stale["digest"])
    assert save("rollback")["revision"]==3
    assert policy.resolve()["settings"]==first["settings"]
    assert policy.resolve()["fingerprint"]!=first["fingerprint"]
    assert not (state/"state").exists()
    assert policy.resolve(state.parent/"other_checkout") is None


@pytest.mark.parametrize("invalid",[
    {"version":1},{"tasks":{"token":20}},{"agents":{"nobody":2}},
    {"models":{"pretend-model":3}},{"max_input_tokens":0},{"max_output_tokens":12001},
    {"default_seconds":18001},{"default_seconds":True},{"session_seconds":172801},
    {"reserve_seconds":30,"session_seconds":30},{"host":{}},{"api_key":"sensitive"},
])
def test_strict_closed_secret_free_settings(state,invalid):
    with pytest.raises(ValueError):
        policy.change(ROOT,"setup",invalid)
    assert not state.exists()


def test_migration_metadata_only_and_drift(state,monkeypatch):
    dedicated=state.parent/"fixture-auth"
    dedicated.mkdir(mode=0o700)
    auth=dedicated/"auth.json"
    auth.write_text("SYNTHETIC-UNREAD")
    auth.chmod(0o600)
    node=state.parent/"fixture-node"
    node.write_text("never execute")
    node.chmod(0o700)
    monkeypatch.setenv(policy.AUTH,str(dedicated))
    monkeypatch.setenv(policy.NODE,str(node))
    before=(state.parent/"state");before.mkdir(mode=0o700)
    machine=before/"machine-id";machine.write_text("synthetic-id");machine.chmod(0o600)
    (before/"state").mkdir(mode=0o700)
    database=before/"state/rig.db"; database.write_bytes(b"unchanged")
    saved=save("migrate")
    profile=policy.resolve()
    for key,path in ((policy.AUTH,dedicated),(policy.NODE,node)):
        monkeypatch.delenv(key)
        assert policy.host_reference(ROOT,key)==str(path)
    public=json.dumps([saved,policy.inspect()])
    assert "private_metadata_only" in public and "unverified" in public
    assert all(secret not in public for secret in [str(dedicated),str(node),"SYNTHETIC-UNREAD","synthetic-id"])
    assert "SYNTHETIC-UNREAD" not in policy._location(ROOT).read_text()
    assert database.read_bytes()==b"unchanged"
    machine.write_text("changed-machine-id")
    assert policy.resolve()["fingerprint"]!=profile["fingerprint"]
    monkeypatch.setenv(policy.NODE,str(state.parent/"other"))
    with pytest.raises(ValueError,match="machine_host_reference_changed"):
        policy.resolve()
    monkeypatch.delenv(policy.NODE)
    auth.chmod(0o644)
    assert policy.inspect()["credential"]=="unsafe"
    auth.unlink()
    assert policy.inspect()["credential"]=="missing"


def test_private_settings_cannot_be_replaced_by_alias(state):
    save("setup")
    path=policy._location(ROOT)
    for mode in (0o644,0o666):
        path.chmod(mode)
        with pytest.raises(ValueError):
            policy.resolve()
    path.chmod(0o600)
    alias=state/"copied"
    os.link(path,alias)
    with pytest.raises(ValueError):
        policy.resolve()
    path.unlink()
    path.symlink_to(alias)
    with pytest.raises(ValueError):
        policy.resolve()


def test_deterministic_timeouts_and_deadline_reserve(state):
    save("setup",{"agents":{"idris":180},"tasks":{"RIG-0002.6":18000},
                  "models":{"subscription-default":210},"default_seconds":120,"reserve_seconds":120})
    active=policy.resolve()
    assert policy.timeout(active,"adam","gpt-6.2-sol","other")==120
    assert policy.timeout(active,"adam","subscription-default","other")==210
    assert policy.timeout(active,"idris","subscription-default","other")==180
    assert policy.timeout(active,"idris","subscription-default","RIG-0002.6")==18000
    budget={"timeout_seconds":18000,"max_input_tokens":1000,"max_output_tokens":200}
    check=lambda value,remaining: policy.check_budget(active,"idris","subscription-default",
                  "RIG-0002.6",value,session_remaining=remaining)
    check(budget,18120)
    with pytest.raises(ValueError,match="machine_session_too_short"):
        check(budget,18119)
    with pytest.raises(ValueError,match="machine_invocation_timeout_exceeded"):
        check(dict(budget,timeout_seconds=18001),50000)
    with pytest.raises(ValueError,match="machine_token_limit_exceeded"):
        check(dict(budget,max_input_tokens=30001),18120)


def test_inspection_checks_expiry_without_renewal(state):
    now=datetime(2026,1,1,tzinfo=timezone.utc)
    for d in (state,state/"plans",state/"plans/example"):
        d.mkdir(mode=0o700)
    path=d/"session.json"
    path.write_text(json.dumps({"session_id":"example","authority_role":"session","expires_at":now.isoformat()}))
    path.chmod(0o600)
    before=path.read_bytes()
    assert policy._sessions(ROOT,now-timedelta(seconds=1))[0]["state"]=="requires_authority_check"
    assert policy._sessions(ROOT,now)[0]["state"]=="expired"
    assert path.read_bytes()==before


def test_fake_clock_session_budget_survives_restart(state,monkeypatch):
    from engine.budgets import DurableBudgetStore, BudgetStoreError
    start=1_800_000_000
    clock=[start]
    monkeypatch.setattr(policy.time,"time",lambda:clock[0])
    save("setup",{"tasks":{"RIG-0002.6":18000},"session_seconds":20000,"reserve_seconds":120})
    active=policy.resolve()
    payload={"task_id":"RIG-0002.6","model":"subscription-default",
             "budget":{"timeout_seconds":18000,"max_input_tokens":900,"max_output_tokens":200}}
    limits={"max_stories":1,"max_provider_invocations":1,"max_duration_seconds":19000,
            "max_input_tokens":900,"max_output_tokens":200,"max_cost_microusd":0}
    db=state/"session.db"
    original=DurableBudgetStore(db,"fixture")
    original.begin_session("receipt",limits,start+18500)
    policy.check_coding_launch(ROOT,active,payload,(original,"receipt"))
    clock[0]+=381
    restarted=DurableBudgetStore(db,"restarted")
    restarted.begin_session("receipt",limits,start+18500)
    with pytest.raises(ValueError,match="machine_session_too_short"):
        policy.check_coding_launch(ROOT,active,payload,(restarted,"receipt"))
    clock[0]=start+18500
    with pytest.raises(BudgetStoreError,match="session_expired"):
        policy.check_coding_launch(ROOT,active,payload,(restarted,"receipt"))
    save("set",{"agents":{"idris":90}})
    with pytest.raises(ValueError,match="machine_policy_changed"):
        policy.check_coding_launch(ROOT,active,payload,(restarted,"receipt"))


def test_explicit_locations_never_infer_a_session(state):
    for d in (state,state/"plans",state/"plans/example"):
        d.mkdir(mode=0o700)
    path=d/"session.json"
    path.write_text(json.dumps({"session_id":"example","authority_role":"session","expires_at":"2022-01-01T00:00:00+00:00"}))
    path.chmod(0o600)
    show=policy.locations(ROOT)
    assert "session" not in show and show["state_db"]==show["usage_db"]==str(state/"state/rig.db")
    assert show["connectivity"]=="not_checked" and show["authority_issued"] is False
    assert policy.locations(ROOT,"example")["session"]["path"]==str(path)
    for name in ("..","other","/tmp/x"):
        with pytest.raises(ValueError):
            policy.locations(ROOT,name)


def test_inspection_reports_external_input_drift(state,capsys):
    save("setup")
    assert policy.inspect()["inputs_changed"] is False
    inventory=state/"model-inventory.json"
    inventory.write_text("[]")
    inventory.chmod(0o600)
    assert policy.main(["validate"])==2
    assert json.loads(capsys.readouterr().out)["inputs_changed"] is True
    save("set",{})
    assert policy.inspect()["inputs_changed"] is False


def test_hardlinked_authentication_is_unsafe_before_migration(state,monkeypatch):
    auth=state.parent/"auth"
    auth.mkdir(mode=0o700)
    file=auth/"auth.json"
    file.write_text("only a synthetic placeholder")
    file.chmod(0o600)
    os.link(file,state.parent/"hard-link")
    monkeypatch.setenv(policy.AUTH,str(auth))
    assert policy.inspect()["credential"]=="unsafe"
    with pytest.raises(ValueError,match="dedicated_private_auth_home_required"):
        policy.change(ROOT,"migrate")


def test_separate_cli_process_and_safe_argument_errors(state,monkeypatch,capsys):
    import subprocess
    import sys
    save("setup",{"agents":{"idris":190}})
    local=policy.inspect()
    child=subprocess.run([sys.executable,"-m","engine.machine_policy","inspect"],cwd=ROOT,
                         text=True,capture_output=True,timeout=30,check=True)
    assert json.loads(child.stdout)==local
    with pytest.raises(SystemExit) as error:
        policy.main(["set","--api-key","synthetic-unexpected-value"])
    assert error.value.code==2
    assert "synthetic-unexpected-value" not in capsys.readouterr().err
    assert policy.resolve()["revision"]==1


def test_migration_rejects_protected_state_and_symlink(state,monkeypatch):
    auth=state/"auth"
    auth.mkdir(mode=0o700,parents=True)
    file=auth/"auth.json"
    file.write_text("fixture")
    file.chmod(0o600)
    node=state.parent/"node"
    node.write_text("unused")
    node.chmod(0o700)
    alias=state.parent/"alias"
    alias.symlink_to(auth)
    monkeypatch.setenv(policy.NODE,str(node))
    monkeypatch.setenv(policy.AUTH,str(auth))
    with pytest.raises(ValueError,match="host_reference_overlaps_protected_root"):
        policy.change(ROOT,"migrate")
    monkeypatch.setenv(policy.AUTH,str(alias))
    with pytest.raises(ValueError,match="dedicated_private_auth_home_required"):
        policy.change(ROOT,"migrate")
    assert not policy._location(ROOT).exists()

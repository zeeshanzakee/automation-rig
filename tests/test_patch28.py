import json
import pytest

from engine.commissioning_audit import inspect_checkout
from engine.intervention import diagnostic, native_diagnostic, review

pytestmark=pytest.mark.unit


def test_inventory_preserves_unreviewed_work_and_rejects_links(tmp_path):
    root=tmp_path.resolve()
    d=root/"rig-build"
    d.mkdir()
    (d/"private").write_text("sensitive")
    (d/"linked").symlink_to(d/"private")
    file=d/"backlog.json"
    file.write_text(json.dumps({"items":[{"id":"E","subtasks":[
        dict(id="done",status="verified",priority="P1"),
        dict(id="next",status="active",priority="P0",dependencies=["done","missing"],
             files_to_modify=["rig-build/linked","../outside"],evidence_ref="not proof"),
        dict(id="later",status="ready",priority="P2")]}]}))
    before=file.read_bytes()
    result=inspect_checkout(root)
    assert file.read_bytes()==before
    assert (result["total"],result["open"])==(2,1)
    row=result["items"][0]
    assert row["dependencies"]==["missing"] and row["referenced"]
    assert row["declared_files"]=={"rig-build/linked":{"sha256":None}}


def incident(**step):
    return dict(session="local-"+"a"*16,complete=False,steps=[dict(phase="baseline",execution="ok"),step])


@pytest.mark.parametrize("phase,agent",[("assess_local","Solomon"),("promote_local","Moshe"),
                                         ("candidate_check","Noah"),("unknown","David")])
def test_advice_never_replays_effects(phase,agent):
    r=incident(phase=phase,failure="credential text")
    assert not review(r)["automatic_retry"]
    assert diagnostic(r).startswith("@"+agent+" ")
    assert "credential" not in diagnostic(r)
    assert "unknown" not in diagnostic(r)
    assert review(incident(phase=phase))["state"]=="unconfirmed"
    with pytest.raises(ValueError):
        diagnostic(dict(r,complete=True))


def test_native_recovery_requires_failed_rig_checkpoint():
    cp=dict(status="interrupted",active_task_id="RIG-0020.11",reason_code="private traceback",
            failure=dict(stage="quality",cause_code="sensitive payload"))
    r=native_diagnostic(cp)
    assert r["draft"].startswith("@Solomon ") and "private" not in r["draft"] and "sensitive" not in r["draft"]
    assert not r["automatic_retry"] and not r["provider_invocations"]
    for update in (dict(status="completed"),dict(active_task_id="other")):
        with pytest.raises(ValueError):
            native_diagnostic(dict(cp,**update))

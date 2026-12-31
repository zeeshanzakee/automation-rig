from copy import deepcopy
import json
import shutil
from types import SimpleNamespace

import pytest

from engine import refinement_commit as rc
from engine.grants import GrantStore
from engine.state import ExecutionStateStore

EXAMPLE = json.loads((rc.ROOT/"docs/refinement-example.json").read_text())


def permissions(preview=None):
    requests = [dict(actor="requirements", permission="requirements.read", scope=rc.MARY_SCOPE)]
    if preview:
        requests += preview["authority"]
    return GrantStore({}, tuple(dict(principal=v["actor"], workflow=rc.FLOW,
                workspace=rc.WID, permission=v["permission"], effect="allow", scope=v["scope"],
                validity={"expires_at":"2099-01-01T00:00:00Z"}) for v in requests))


def test_split_rejects_loss_duplicate_and_unknown_consumer():
    for field in ("tests", "ordinals", "downstream"):
        req = deepcopy(EXAMPLE)
        if field == "downstream":
            req[field].clear()
        else:
            req["allocations"][0][field].pop()
        with pytest.raises(ValueError):
            rc.project(rc.ROOT, req)


def test_review_queue_unchanged_selection_yields_to_independent_work(tmp_path):
    base = rc.load_planning_baseline()
    store = ExecutionStateStore(tmp_path/"state.db")
    queue = {"tasks":["RIG-0002.6","RIG-0003.3","RIG-0010.1"]}
    first = rc.diagnose(base, queue, permissions(), store)
    one = first["next_review"]["candidate"]
    assert one
    second = rc.diagnose(base, queue | {"previous":first["next_review"]}, permissions(), store)
    assert second["next_review"]["candidate"] != one
    assert one in second["next_review"]["referred"] and second["mary"]["complete"]
    third = rc.diagnose(base, queue | {"previous":second["next_review"]}, permissions(), store)
    assert all(one not in wave for wave in third["waves_for_review"])
    assert not third["dispatch_authorised"] and not third["activation_authorised"]


def test_planning_ref_is_atomic_recoverable_and_withdrawable(tmp_path):
    root = tmp_path/"checkout"
    root.mkdir()
    def git(*args):
        return rc._git(root,*args)
    git("init","-q")
    for folder in ("rig-build", "governance"):
        shutil.copytree(rc.ROOT/folder,root/folder)
    git("add","-A")
    git("commit","-qm","test baseline")
    preview = rc._snapshot(root, EXAMPLE)[0]
    approval = dict(action="quality.assess", principal="quality", approved_by="reviewer",
                    approval_ref="review", approval_kind="delegated_quality", fingerprint=preview["plan"],
                    resource=preview["quality_resource"], created_at="2020-01-01T00:00:00Z",
                    expires_at="2099-01-01T00:00:00Z")
    args = dict(expected=preview["plan"], approval_ref="review", grants=permissions(preview),
                approvals=SimpleNamespace(lookup=lambda ref:approval), store=ExecutionStateStore(tmp_path/"state.db"))
    for change in ({"expected":"changed"},{"grants":GrantStore({},())},{"approvals":None}):
        with pytest.raises((PermissionError,ValueError)):
            rc.transact(root, EXAMPLE, **(args | change))
    assert not rc._reference(root,preview["ref"])
    first = rc.transact(root, EXAMPLE, **args)
    assert first["status"] == "staged_for_review"
    assert git("rev-parse","HEAD") == preview["base"] and not git("status","--porcelain")
    assert set(git("diff","--name-only","HEAD",first["commit"]).splitlines()) == set(preview["outputs"])
    rows = {r["id"]:r for r in rc.flatten_items(json.loads(git("show", first["commit"]+":rig-build/backlog.json")))}
    parent = rows[EXAMPLE["task"]]
    assert not parent["dispatchable"] and len(parent["subtasks"]) == 2
    assert set(rows["RIG-0010.1"]["dependencies"]) >= {s["id"] for s in parent["subtasks"]}
    assert all(not c["dispatchable"] and c["status"] == "proposed" for c in parent["subtasks"])
    assert rc.transact(root, EXAMPLE, **args)["status"] == "recovered"
    extra = root/"unrelated"
    extra.write_text("preserve")
    with pytest.raises(ValueError,match="clean_checkout"):
        rc.transact(root,EXAMPLE,rollback=True,**args)
    assert extra.read_text() == "preserve"
    extra.unlink()
    assert rc.transact(root,EXAMPLE,rollback=True,**args)["status"] == "withdrawn"
    assert rc._reference(root,first["ref"]) == preview["base"]
    with pytest.raises(ValueError,match="already_withdrawn"):
        rc.transact(root,EXAMPLE,**args)

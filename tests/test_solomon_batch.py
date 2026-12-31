"""Synthetic, isolated proof of bounded delegation. Never invoke a live provider."""
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import replace
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import shutil
import sys

import pytest

from engine import autonomous_goal as auto, native_delivery, session_prepare as sp, structured_host as host
from engine.backlog import flatten_items
from engine.foundation import ROOT
from engine.model_routing import Model
from tests.test_session_prepare import checkouts, git, route

TASKS = ["RIG-0009.25", "RIG-0009.26", "RIG-0009.27"]
MODEL = Model("luna","openai","subscription-default","cli","subscription",
              ("coding","interpret"),16384,4096,300,True,True)
SID = "batch"


def _fixture(checkouts, monkeypatch, *, synthetic=False):
    root, source, workspace, trees, interpreter, state = checkouts
    path = root/"rig-build/backlog.json"
    backlog = json.loads(path.read_text())
    tasks = {t["id"]:t for t in flatten_items(backlog)}
    changes = {}
    for tid in TASKS:
        task = tasks[tid]
        task.update(status="proposed", evidence_status="not_run")
        for key in ("evidence_ref", "implementation_evidence_ref"):
            task.pop(key,None)
        for name in task["files_to_modify"]:
            destination = root/name
            destination.parent.mkdir(exist_ok=True)
            if synthetic:
                destination.write_text("# synthetic preimage\n")
            else:
                shutil.copyfile(ROOT/name, destination)
    path.write_text(json.dumps(backlog,indent=2)+"\n")
    if synthetic:
        # Only the disposable clone has fake story content and fixture tests.
        interpreter = Path(sys.executable).parent.resolve()/Path(sys.executable).name
        shutil.copytree(ROOT/"engine",root/"engine",ignore=shutil.ignore_patterns("__pycache__"),
                        dirs_exist_ok=True)
        spec = root/"rig-build/requirements/test_specifications.json"
        data = json.loads(spec.read_text())
        for tid in TASKS:
            code, tests = tasks[tid]["files_to_modify"]
            (root/code).write_text("# synthetic preimage\n")
            cases = next(row["cases"] for row in data["items"] if row["backlog_ref"]==tid)
            body = "from pathlib import Path\n"
            for i, case in enumerate(cases):
                case["pytest_node_id"] = tests[:-3].replace("/",".")+"::test_fixture_"+str(i)
                body += f"def test_fixture_{i}():\n    assert {tid!r} in Path({code!r}).read_text()\n"
            changes[code] = {"summary":"Disposable fixture only","changes":[
                dict(path=name,previous_sha256=hashlib.sha256((root/name).read_bytes()).hexdigest(),content=value)
                for name,value in ((code,f"FIXTURE = {tid!r}\n"),(tests,body))]}
        spec.write_text(json.dumps(data,indent=2)+"\n")
        (root/".gitignore").write_text(".venv/\n__pycache__/\n.pytest_cache/\n")
        (root/"pyproject.toml").write_text("[tool.pytest.ini_options]\n")
        _synthetic_cli(monkeypatch,root,state,interpreter,changes)
    git(root,"add",".")
    git(root,"-c","user.name=Fixture","-c","user.email=fixture@example.invalid","commit","-m","Disposable fixture")
    git(source,"merge","--ff-only",git(root,"rev-parse","HEAD"))
    git(source,"branch","-m","rig/fixture-batch")
    monkeypatch.setattr(host,"_inventory",lambda _:MODEL)
    if not synthetic:
        monkeypatch.setattr(host,"_host_identity",lambda _:"a"*64)
    bundle = sp.preview(root,source,workspace,trees,interpreter,milestone="MS-0.4",task_ids=TASKS,
                        session_id=SID,routing={t:route(t) for t in TASKS},standalone=True,
                        author_name="Fixture",author_email="fixture@example.invalid",max_context_bytes=65536)
    return root, sp.write_preview(bundle,root)/"preview.json"


def _synthetic_cli(monkeypatch,root,state,interpreter,changes):
    from engine import registry, foundation, self_build, grants, workflow, dispatch, runtime
    from engine.candidate_isolation import MacOSCandidateIsolation
    import tools.workspace.discover as discovery
    import tools.ai.execute_coding_task as coding_tool
    import tools.quality.prepare_review as preparation
    for module in (registry, foundation, self_build, grants, workflow, dispatch, runtime, coding_tool,
                   preparation, host, auto):
        monkeypatch.setattr(module,"ROOT",root)
    monkeypatch.setattr(discovery,"FOUNDATION_ROOT",root)
    # Only synthetic fixture code runs. No native sandbox certification here.
    monkeypatch.setattr(MacOSCandidateIsolation,"prepare",
                        lambda self,command,cwd,*,deadline_monotonic: nullcontext((command,{})))
    for key in ("OPENAI_API_KEY","CODEX_API_KEY"):
        monkeypatch.delenv(key,raising=False)
    auth = state.parent/"fixture-auth"
    auth.mkdir(mode=0o700)
    (auth/"auth.json").write_text("{}")
    (auth/"auth.json").chmod(0o600)
    monkeypatch.setenv("RIG_CODEX_AUTH_HOME",str(auth))
    cli = Path(shutil.which("codex")).resolve(strict=True)
    assert cli == state.parent/"bin/codex-fixture"
    cli.write_text("#!"+str(interpreter)+"\nchanges="+repr(changes)+"\n"+'''
import sys, json
from pathlib import Path
request=json.load(sys.stdin)
if request.get("operation")=="interpret":
    report=request["task"]["report"]
    path=report["changed_files"][0]["path"]
    answer={"summary":"Synthetic review only","categories":{
        c:{"status":"supported","rationale":"Synthetic evidence for this exact fixture candidate.","evidence":[path]}
        for c in ("architecture","contracts","coverage","permission","security","traceability")}}
    answer["categories"]["coverage"]["evidence"]=[
        "AC"+str(i)+"|"+path+"|Synthetic evidence for this exact fixture criterion."
        for i in range(1,1+len(report["acceptance_criteria"]))]
else:
    answer=changes[request["edit_scope"][0]]
    operations={r["path"]:r["operation"] for r in json.loads(request["task"]["prompt"])["proposal_contract"]["files"]}
    for item in answer["changes"]:
        body=item.pop("content")
        if operations[item["path"]]=="append":
            item["append"]=body
        else:
            item["edits"]=[dict(before="# synthetic preimage",after=body.rstrip())]
Path(sys.argv[sys.argv.index("--output-last-message")+1]).write_text(json.dumps(answer))
print(json.dumps({"type":"turn.completed","usage":{"input_tokens":100,"output_tokens":50}}))
''')
    cli.chmod(0o700)
    monkeypatch.setattr(host,"_environment",lambda _:(auth,str(cli)))
    validator = lru_cache(None)(workflow.validate_registry)
    monkeypatch.setattr(workflow,"validate_registry",validator)
    monkeypatch.setattr(dispatch,"validate_registry",validator)
    monkeypatch.setattr(workflow,"_contract_schemas",lru_cache(None)(workflow._contract_schemas))
    monkeypatch.setattr(dispatch,"_load_schemas",lru_cache(None)(dispatch._load_schemas))


def test_three_story_synthetic_native_loop_and_evidence(checkouts,monkeypatch):
    root, plan = _fixture(checkouts,monkeypatch,synthetic=True)
    view = auto.preview(plan,"Owner",root)
    auto.approve(plan,"Owner",view["approval_digest"],root)
    result = auto.run(root,SID)
    assert result["status"] == "completed", result.get("reason_code")
    assert auto.run(root,SID)["completed"] == TASKS
    report = auto.evidence(root,SID)
    assert report["combined_actual"] == {"input_tokens":600,"output_tokens":300}
    assert report["provider_invocations"] == 6 and not report["release_approved"]
    assert len(report["reviews"]) == 3
    assert len({r["review_execution_id"] for r in report["reviews"]}) == 3
    _check_decision_binding(root, report["reviews"], monkeypatch)


def _check_decision_binding(root, reviews, monkeypatch):
    store = auto._store(root)
    db = auto.shared_state_database(root)
    quality, merge, acceptance = [store.lookup(ref) for ref in reviews[0]["decisions"]]
    foreign = reviews[1]["review_execution_id"]
    for record in (quality,merge,acceptance):
        assert auto.validate_delegated_record(store,record,db)
        assert not auto.validate_delegated_record(store,dict(record,review_execution_id=foreign),db)
    original = store.lookup
    with monkeypatch.context() as sub:
        sub.setattr(store,"lookup",lambda ref: None if ref == quality["approval_ref"] else original(ref))
        assert not auto.validate_delegated_record(store,merge,db)
        assert not auto.validate_delegated_record(store,acceptance,db)
    with monkeypatch.context() as sub:
        sub.setattr(store,"lookup",lambda ref: None if ref == merge["approval_ref"] else original(ref))
        assert not auto.validate_delegated_record(store,acceptance,db)
    with monkeypatch.context() as sub:
        read = host.private_json
        sub.setattr(host,"private_json",lambda path:dict(read(path),revision="f"*64))
        with pytest.raises(ValueError,match="frozen_receipt_changed"):
            auto.evidence(root,SID)


def test_canonical_owner_preview_and_preflight(checkouts, monkeypatch):
    root, plan = _fixture(checkouts,monkeypatch)
    source = checkouts[1]
    candidates = {row["task_id"]:row for row in auto.eligible(source)["candidates"]}
    assert all(candidates[t]["requires_refinement"] and not candidates[t]["ready"] for t in TASKS)
    batch = native_delivery.check_batch(source,TASKS)
    assert batch["ordered"] == TASKS and not batch["shared_paths"] and not batch["dispatch_authorised"]
    p = auto.preview(plan,"Owner",root)
    assert [row["task_id"] for row in p["stories"]] == TASKS
    assert p["combined_limits"]["max_provider_invocations"] == 6
    assert p["combined_limits"]["max_input_tokens"] == 3000 + 3*host.BUDGET["max_input_tokens"]
    assert p["combined_limits"]["max_output_tokens"] == 600 + 3*host.BUDGET["max_output_tokens"]
    assert len({auto._frozen(root,auto._bound(p,t)) for t in TASKS}) == 3
    with pytest.raises(ValueError,match="digest_mismatch"):
        auto.approve(plan,"Owner",p["goal_digest"],root)
    for small in (replace(MODEL,max_input_tokens=8192),replace(MODEL,max_seconds=80)):
        monkeypatch.setattr(host,"_inventory",lambda _:small)
        with pytest.raises(ValueError,match="independent_review_model_not_authorised"):
            auto.preview(plan,"Owner",root)
    assert not (checkouts[-1]/"state/approvals.db").exists()
    altered = deepcopy(p)
    altered["stories"][1].update({k:p["stories"][0][k] for k in ("edit_scope","preimages")})
    with pytest.raises(ValueError,match="overlapping"):
        auto._check(altered)
    for n in (1,2,3):
        limits = dict(p["implementation_limits"],max_provider_invocations=n,max_stories=n)
        assert auto.combined(limits,n)["max_provider_invocations"] == 2*n
    for n in (0,4):
        with pytest.raises(ValueError,match="one_to_three"):
            auto.combined(p["implementation_limits"],n)
    for change in (dict(max_provider_invocations=4),dict(max_retries=1),dict(paid_api_fallback=True)):
        with pytest.raises(ValueError,match="budget_invalid"):
            auto.combined(dict(p["implementation_limits"],**change),3)


def test_criterion_citations_must_cover_exact_current_candidate_in_order():
    path = "engine/metrics.py"
    report = dict(acceptance_criteria=["first","second"],changed_files=[dict(path=path)],
                  test_evidence_sha256="c"*64)
    one = "AC1|"+path+"|The candidate calculates the expected count."
    two = "AC2|"+"c"*64+"|Noah exercised the missing value regression."
    def check(entries):
        auto.criterion_evidence(dict(categories=dict(coverage=dict(evidence=entries))),report)
    check([one,two])
    for entries in ([one], [two,one], [one,one], [one,two,two], [one.replace(path,path+".bak"),two],
                    [one,two.replace("c"*64,"e"*64)], [one,"AC2|"+path+"|ok"]):
        with pytest.raises(ValueError,match="criterion"):
            check(entries)


def test_driver_bounds_repetition_and_foreign_stories(monkeypatch):
    from unittest.mock import Mock
    policy = dict(policy=auto.BATCH,source_root="/fixture",session_id=SID,
                  stories=[dict(task_id=t) for t in TASKS])
    monkeypatch.setattr(auto,"_session",lambda *_:(policy,{}))
    monkeypatch.setattr(auto,"_driver_lock",lambda *_:nullcontext())
    monkeypatch.setattr(auto,"session_status",lambda *_:dict(status="interrupted"))
    decision = Mock()
    monkeypatch.setattr(auto,"_endorse",decision)
    def gate(tid,code):
        return dict(status="blocked",reason_code=code+":"+tid,operator_parent_cleanup=dict(status="released"))
    blocked = [gate(t,c) for t in TASKS for c in auto.BLOCKS]
    runtime = Mock(side_effect=blocked+[dict(status="completed",completed=TASKS)])
    monkeypatch.setattr(auto,"run_session",runtime)
    assert auto.run(ROOT,SID)["completed"] == TASKS
    assert [c.args[-2:] for c in decision.call_args_list] == [(t,s) for t in TASKS for s in auto.STAGES]
    decision.reset_mock()
    monkeypatch.setattr(auto,"run_session",Mock(return_value=blocked[0]))
    with pytest.raises(ValueError,match="repeated_stage"):
        auto.run(ROOT,SID)
    decision.assert_called_once()
    decision.reset_mock()
    for stop in (gate("RIG-0008.6",next(iter(auto.BLOCKS))),gate(TASKS[1],"session_accounting_reconciliation_required")):
        monkeypatch.setattr(auto,"run_session",Mock(return_value=stop))
        assert auto.run(ROOT,SID) == stop
    monkeypatch.setattr(auto,"run_session",Mock(return_value=dict(blocked[0],operator_parent_cleanup={})))
    with pytest.raises(ValueError,match="cleanup_unverified"):
        auto.run(ROOT,SID)
    decision.assert_not_called()


def test_batch_revocation_and_inventory_drift(checkouts,monkeypatch):
    root,plan = _fixture(checkouts,monkeypatch)
    view = auto.preview(plan,"Owner",root)
    auto.approve(plan,"Owner",view["approval_digest"],root)
    policy,env = auto._session(root,SID)
    assert env["task_allowlist"] == TASKS
    with pytest.raises(ValueError,match="scope_mismatch"):
        auto._bound(policy,"RIG-0008.6")
    with monkeypatch.context() as sub:
        sub.setattr(host,"_inventory",lambda root:replace(MODEL,max_seconds=299))
        with pytest.raises(ValueError,match="identity_changed"):
            auto._session(root,SID)
    with pytest.raises(ValueError,match="owner_mismatch"):
        auto.revoke(root,SID,"Other")
    assert auto.revoke(root,SID,"Owner")["status"] == "delegation_revoked"
    with pytest.raises(ValueError,match="expired_or_revoked"):
        auto.run(root,SID)
    assert not auto.shared_state_database(root).exists()

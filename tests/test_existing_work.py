"""Synthetic provider only. Exercise the real quality skill, gateway and ledgers."""
import json
import sqlite3
import subprocess

import pytest

from engine import existing_work as work, existing_evidence as ev, structured_host as host
from engine.approvals import ApprovalStore
from engine.backlog import validate_backlog
from engine.model_routing import Model
from engine.runtime_paths import runtime_grant_path, shared_state_database
from engine.state import ExecutionStateStore

ROOT = work.ROOT
SID = ev.WORKFLOW
OWNER = "Test Owner"
MODEL = Model("luna", "openai", "subscription-default", "cli", "subscription", ("interpret",),
              16384, 8192, 300, True, True)
pytestmark = pytest.mark.unit


def catalogue_inputs():
    nodes = json.loads((ROOT / "config/regression-inventory.json").read_bytes())["nodes"]
    summary = dict(status="python_regression_checked", acceptance="pending_solomon", release_authorised=False,
                   junit=dict(count=len(nodes), sha256="b"*64))
    return summary, nodes


@pytest.fixture(scope="module")
def materials():
    summary, nodes = catalogue_inputs()
    return dict(version=1, regression=summary, packets=ev.packets(ROOT, summary, nodes))


@pytest.fixture
def private(tmp_path, monkeypatch, materials):
    directory = tmp_path.resolve() / "private"
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR", str(directory))
    # Keep the test independent of later legitimate lifecycle transitions.
    read = ev.read

    def fixture_read(root, name):
        document = read(root, name)
        if name == "backlog" and root == ROOT:
            items = ev.tasks(document)
            for sid in ev.STORIES:
                items[sid].update(status="proposed", evidence_status="not_run")
                items[sid].pop("existing_work_acceptance", None)
        return document

    monkeypatch.setattr(ev, "read", fixture_read)
    db = shared_state_database(ROOT)
    db.parent.mkdir(parents=True, mode=0o700)
    ExecutionStateStore(db)
    ApprovalStore(db.parent / "approvals.db")
    grants = runtime_grant_path(ROOT)
    grants.parent.mkdir(parents=True)
    grants.write_text(json.dumps(dict(version="1.0.0", grants=[], authorization=dict(
        authorizing_party="human_operator", authorized_on="2026-12-31", authorization_record="Offline fixture",
        purpose="Synthetic testing only", exclusions=["live use"]))))
    monkeypatch.setattr(host, "_environment", lambda _: (directory.parent / "auth", "/tmp/fixture-codex"))
    monkeypatch.setattr(host, "_inventory", lambda _: MODEL)
    monkeypatch.setattr(host, "CodexCLIAdapter", lambda **kwargs: pytest.fail("unexpected provider"))
    monkeypatch.setattr(work, "_confirm", lambda *args: pytest.fail("unexpected owner confirmation"))
    key = host.digest(materials)
    ref = ev._directory(ROOT, create=True) / (key + ".json")
    ref.write_text(json.dumps(materials))
    ref.chmod(0o600)
    return key


def current():
    return ev.tasks(ev.read(ROOT, "backlog"))


class Reviewer:
    def __init__(self):
        self.calls = []
        self.reject = set()

    def invoke(self, payload, **kwargs):
        report = payload["input"]["report"]
        sid = report["id"]
        self.calls.append(sid)
        sha = report["test_evidence_sha256"]
        entries = {k: dict(status="supported", rationale="Fixture checked the scoped evidence only.", evidence=[sha])
                   for k in ("architecture", "coverage", "contracts", "permission", "security", "traceability")}
        entries["coverage"]["evidence"] = ["AC%d|%s|The observed case directly tested %s." %
                                            (i, sha, criterion[:130]) for i, criterion in enumerate(report["acceptance_criteria"], 1)]
        if sid in self.reject:
            entries["security"]["status"] = "insufficient_evidence"
        return dict(output=dict(categories=entries, summary="Synthetic independent response."),
                    usage=dict(input_tokens=12000, output_tokens=1000))


def reviewer(monkeypatch):
    adapter = Reviewer()
    monkeypatch.setattr(host, "CodexCLIAdapter", lambda **kwargs: adapter)
    monkeypatch.setattr(work, "_confirm", lambda action, owner, details: work._owner(owner))
    return adapter


def test_each_story_preview_only_and_exact_route(private):
    for sid in ev.STORIES:
        plan = work.preview(ROOT, private, sid)
        data = plan["payload"]["input"]
        assert data["report"]["changed_files"] == []
        assert plan["provider_invocations"] == 0 and not plan["endorsement_authorised"]
        assert data["task_id"] == sid and "dependencies" not in data["report"]
        assert plan["payload"]["edit_scope"] == [] and len(plan["required_grants"]) == 5
        assert plan["payload"]["workflow_id"] == "solomon.review"
        assert not work._private(ROOT)[1].lookup(plan["approval_id"])
    assert len(ev.STORIES) == 13


def test_decision_registered_end_to_end(private, monkeypatch):
    adapter = reviewer(monkeypatch)
    adapter.reject.add(ev.FOLLOW)
    stories = [SID, ev.FOLLOW]
    assert work.review(ROOT, private, stories, OWNER) == {}
    assert adapter.calls == stories
    approved, pending = work.outcomes(ROOT, private, current(), stories)
    assert set(approved) == {SID}, pending
    assert "insufficient" in pending[ev.FOLLOW]
    assert len(approved[SID]["judgments"]) == 4 and not approved[SID]["release_authorised"]
    session = work.DurableBudgetStore.inspect_session(shared_state_database(ROOT), approved[SID]["session"])
    assert session["stories"] == session["invocations"] == 2
    assert session["accounting_state"] == "settled" and session["actual_reported"]["input_tokens"] == 24000
    assert work.session_budget_context.get() is None
    assert len(work.review(ROOT, private, stories, OWNER)) == 2
    assert adapter.calls == stories and current()[SID]["status"] == "proposed"


def test_retention_requires_complete_successful_inputs_and_private_file(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR", str(tmp_path.resolve() / "private"))
    summary, nodes = catalogue_inputs()
    with pytest.raises(ValueError, match="checked_regression_required"):
        ev.retain(ROOT, dict(summary, status="failed"), nodes)
    reduced = [n for n in nodes if not n.endswith("::test_inactive_tools")]
    with pytest.raises(ValueError, match="story_tests_missing"):
        ev.retain(ROOT, dict(summary, junit=dict(summary["junit"], count=len(reduced))), reduced)
    run = ev.retain(ROOT, summary, nodes)
    book = ev.load(ROOT, run)
    assert len(book["packets"]) == 13
    file = ev._directory(ROOT) / (run + ".json")
    file.chmod(0o644)
    with pytest.raises(ValueError, match="private_file_required"):
        ev.load(ROOT, run)
    file.chmod(0o600)
    book["packets"][SID]["facts"] = {}
    file.write_text(json.dumps(book))
    with pytest.raises(ValueError, match="changed_story_run"):
        ev.load(ROOT, run)
    with pytest.raises(ValueError, match="invalid_story_run"):
        ev.load(ROOT, "../" + run)


def test_only_own_criteria_and_immutable_review_scope(private):
    book = ev.load(ROOT, private)
    items = current()
    item = items[SID]
    original = ev.report(book, item)
    item["dependencies"] = ["RIG-0008.6"]
    item["description"] += " A later editorial change."
    item["title"] += " (editorial)"
    assert ev.report(book, item) == original
    item["acceptance_criteria"][0] += " additional work"
    with pytest.raises(ValueError, match="criterion_changed"):
        ev.report(book, item)
    for sid in ("RIG-0007.7", "RIG-0007.8", "RIG-0008.6", "RIG-0009.25"):
        with pytest.raises(ValueError, match="outside_existing_work_scope"):
            work._eligible(items[sid])
    for state in ("active", "blocked", "verified", "cancelled"):
        with pytest.raises(ValueError):
            work._eligible(dict(item, status=state))


def test_no_forged_worksheet_or_changed_call(private):
    item = current()[SID]
    item["judgments"] = [{"verdict": "passed"}] * 4
    with pytest.raises(ValueError, match="retained_receipt_not_completed"):
        work.decision(ROOT, private, item)
    plan = work.preview(ROOT, private, SID)
    with pytest.raises(ValueError, match="existing_work_requires_direct_owner"):
        host.execute(plan, delegated=True)
    plan["payload"]["reason"] = "rubber stamp"
    with pytest.raises(ValueError, match="semantic_preview_changed"):
        host.execute(plan)


def test_review_without_approval_explicit_denial_or_runtime_inventory(private):
    plan = work.preview(ROOT, private, SID)
    with pytest.raises(ValueError, match="exact_semantic_approval_and_grants_required"):
        host.execute(plan)
    path = runtime_grant_path(ROOT)
    config = json.loads(path.read_bytes())
    config["grants"] = [dict(plan["required_grants"][0], effect="deny", grant_id="fixture", provenance="Test denial",
                             validity={"expires_at": "2099-01-01T00:00:00Z"})]
    path.write_text(json.dumps(config))
    assert work.review(ROOT, private, [SID], OWNER) == {SID: "explicit_review_denial"}
    path.unlink()
    assert work.review(ROOT, private, [SID], OWNER) == {SID: "grant_store_unavailable"}


def test_owner_identity_and_interactive_approval_required(monkeypatch):
    for owner in ("Solomon", "quality", "Mary", "Idris", "sarratum", " ", None):
        with pytest.raises(ValueError):
            work._owner(owner)
    monkeypatch.setattr(work.sys.stdin, "isatty", lambda: False)
    with pytest.raises(ValueError, match="owner_terminal_required"):
        work._confirm("RECORD", OWNER, {})


def test_missing_settlement_blocks_positive_review(private, monkeypatch):
    reviewer(monkeypatch)
    assert not work.review(ROOT, private, [SID], OWNER)
    item = current()[SID]
    decision = work.decision(ROOT, private, item)
    with sqlite3.connect(shared_state_database(ROOT)) as db:
        db.execute("DELETE FROM usage_event_keys WHERE event_key=?", (decision["invocation"] + ":1:succeeded",))
    with pytest.raises(ValueError, match="solomon_usage_receipt_missing"):
        work.decision(ROOT, private, item)


def test_criterion_anchors_complete_and_in_order(private, monkeypatch):
    adapter = reviewer(monkeypatch)
    invoke = adapter.invoke

    def altered(*args, **kwargs):
        result = invoke(*args, **kwargs)
        result["output"]["categories"]["coverage"]["evidence"].reverse()
        return result

    adapter.invoke = altered
    assert not work.review(ROOT, private, [SID], OWNER)
    with pytest.raises(ValueError, match="criterion_evidence_invalid"):
        work.decision(ROOT, private, current()[SID])


def _linked(tmp_path, monkeypatch):
    """Real disposable Git pair. No writes to any user checkout."""
    import shutil
    ctrl = tmp_path.resolve() / "controller"
    target = tmp_path.resolve() / "recipient"
    ctrl.mkdir()

    def command(*args):
        subprocess.run(["git", "-c", "user.name=Unit Test", "-c", "user.email=test@example.invalid",
                        "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, cwd=ctrl)

    command("init", "-b", "main")
    for rel in ("rig-build/backlog.json", "tools/delivery/manifests/reconcile_story.json",
                "rig-build/architecture/permission-vocabulary.json", "contracts/runtime-grant-store.v1.schema.json",
                "contracts/permission-grant.v1.schema.json", ".gitignore"):
        (ctrl / rel).parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(ROOT / rel, ctrl / rel)
    # Give this fixture an outstanding predecessor, without changing its own criteria.
    before = ev.read(ROOT, "backlog")
    ev.tasks(before)["RIG-0001.23"].update(dependencies=["RIG-0001.22"], status="blocked",
        readiness_hold=dict(owner="delivery", reason="dependency_not_verified", dependency_ids=["RIG-0001.22"]))
    (ctrl / "rig-build/backlog.json").write_text(json.dumps(before, indent=2) + "\n")
    command("add", ".")
    command("commit", "-m", "Fixture")
    command("worktree", "add", "-b", "rig/accept-fixture", str(target))
    grant = runtime_grant_path(ctrl)
    grant.parent.mkdir(parents=True)
    shutil.copyfile(runtime_grant_path(ROOT), grant)
    monkeypatch.setattr(work, "ROOT", ctrl)
    return ctrl, target


def test_record_only_positive_scoped_story_on_linked_worktree(private, monkeypatch, tmp_path):
    adapter = reviewer(monkeypatch)
    adapter.reject.add(SID)
    stories = ["RIG-0001.23", SID, ev.FOLLOW]
    assert not work.review(ROOT, private, stories, OWNER)
    ctrl, target = _linked(tmp_path, monkeypatch)
    before = ev.read(ctrl, "backlog")
    rows = ev.tasks(before)
    assert any(rows[d]["status"] != "verified" for d in rows[stories[0]]["dependencies"])
    result = work.record(ctrl, target, private, stories, OWNER)
    assert result["recorded"] == [stories[0], ev.FOLLOW] and set(result["pending"]) == {SID}, result
    assert not result["release_authorised"]
    assert work.git(target, "diff", "--name-only") == "rig-build/backlog.json"
    after = ev.read(target, "backlog")
    assert not validate_backlog(after)
    assert ev.read(ctrl, "backlog") == before
    updated = ev.tasks(after)
    for sid in result["recorded"]:
        task = updated[sid]
        assert task["status"] == "verified" and task["evidence_status"] == "independently_accepted"
        trace = task["existing_work_acceptance"]
        assert len(trace["criteria"]) == 5 and trace["reviewer"] == "Solomon"
        assert trace["record_approval"] == result["approval"] and "The observed case" not in str(task)
        if "readiness_hold" in rows[sid]:
            assert rows[sid].pop("readiness_hold") == trace["prior_planning_hold"]
        rows[sid].update(task)
    assert before == after
    assert "readiness_hold" not in updated[stories[0]]
    assert updated[stories[0]]["existing_work_acceptance"]["prior_planning_hold"]["owner"] == "delivery"
    repeat = work.record(ctrl, target, private, stories, OWNER)
    assert not repeat["recorded"] and repeat["already_recorded"] == result["recorded"]
    assert not json.loads(runtime_grant_path(ctrl).read_bytes())["grants"]


def test_conflicting_edit_and_controller_target_refused(private, monkeypatch, tmp_path):
    reviewer(monkeypatch)
    assert not work.review(ROOT, private, [SID], OWNER)
    ctrl, target = _linked(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="separate_linked_worktree_required"):
        work.record(ctrl, ctrl, private, [SID], OWNER)
    path = target / "rig-build/backlog.json"
    edited = path.read_bytes() + b"\n"
    monkeypatch.setattr(work, "_confirm", lambda *_: path.write_bytes(edited))
    with pytest.raises(ValueError, match="backlog_revision_conflict"):
        work.record(ctrl, target, private, [SID], OWNER)
    assert path.read_bytes() == edited


def test_record_requires_separate_confirmation_and_no_matching_deny(private, monkeypatch, tmp_path):
    reviewer(monkeypatch)
    assert not work.review(ROOT, private, [SID], OWNER)
    ctrl, target = _linked(tmp_path, monkeypatch)
    original = ev.read(target, "backlog")
    def decline(*args):
        raise ValueError("cancelled")
    monkeypatch.setattr(work, "_confirm", decline)
    with pytest.raises(ValueError, match="cancelled"):
        work.record(ctrl, target, private, [SID], OWNER)
    assert ev.read(target, "backlog") == original
    monkeypatch.setattr(work, "_confirm", lambda *_: None)
    inventory = runtime_grant_path(ctrl)
    config = json.loads(inventory.read_bytes())
    config["grants"] = [dict(work._grants(ctrl, target, [SID])[0], effect="deny", grant_id="fixture", provenance="Test denial",
                             validity={"expires_at": "2099-01-01T00:00:00Z"})]
    inventory.write_text(json.dumps(config))
    with pytest.raises(ValueError, match="record_permission_denied"):
        work.record(ctrl, target, private, [SID], OWNER)
    assert ev.read(target, "backlog") == original

def test_first_use_explicit_empty_setup_never_replaces_inventory(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR", str(tmp_path.resolve() / "isolated"))
    confirmations = []
    monkeypatch.setattr(work, "_confirm", lambda *args: confirmations.append(args))
    assert work.prepare(ROOT, OWNER)["grants_created"] == 0
    path = runtime_grant_path(ROOT)
    before = path.read_bytes()
    assert not json.loads(before)["grants"] and not path.stat().st_mode & 0o077
    assert work.prepare(ROOT, OWNER)["provider_invocations"] == 0
    assert len(confirmations) == 1 and path.read_bytes() == before
    path.unlink()
    with pytest.raises(ValueError, match="recover_existing_runtime_inventory"):
        work.prepare(ROOT, OWNER)
    assert not path.exists()


def test_check_does_not_issue_approvals_or_execute(private):
    plan = work.preview(ROOT, private, SID)
    assert work.readiness(ROOT, private, [SID])["provider_invocations"] == 0
    assert not work._private(ROOT)[1].lookup(plan["approval_id"])
    assert work.outcomes(ROOT, private, current(), [SID])[0] == {}


def test_ambiguous_session_receipt_prevents_record(private, monkeypatch):
    reviewer(monkeypatch)
    assert not work.review(ROOT, private, [SID], OWNER)
    item = current()[SID]
    supported = work.decision(ROOT, private, item)
    with sqlite3.connect(shared_state_database(ROOT)) as conn:
        conn.execute("UPDATE continuation_reservations SET settled=0 WHERE effect_key=?",
                     ("provider:" + supported["invocation"],))
    with pytest.raises(ValueError, match="missing_review_session_settlement"):
        work.decision(ROOT, private, item)

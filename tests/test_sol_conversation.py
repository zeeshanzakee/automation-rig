"""Aharon's opt-in session. Exercise the registered gateway with a synthetic CLI."""
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from engine import adam_chat as chat, structured_host as host
from engine.runtime_paths import runtime_grant_path
from providers.codex_cli import CodexCLIAdapter

pytestmark = pytest.mark.integration
ROOT = host.ROOT
SOL = dict(profile="sol", model="gpt-6.2-sol", provider="openai", billing="subscription",
           transport="cli", capabilities=["interpret"], available=True, authorised=True,
           max_input_tokens=30000, max_output_tokens=12000, max_seconds=300)
LUNA = dict(SOL, profile="luna", model="subscription-default")


@pytest.fixture
def inventory(tmp_path, monkeypatch):
    state = tmp_path.resolve() / "private"
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR", str(state))
    state.mkdir(mode=0o700)
    path = state / "model-inventory.json"

    def write(*rows):
        path.write_text(json.dumps([LUNA, *rows]))
        path.chmod(0o600)
        return path
    write(SOL)
    return write


@pytest.fixture
def console(inventory, monkeypatch):
    state = host.shared_state_root(ROOT)
    (state / "state").mkdir(mode=0o700)
    db = host.shared_state_database(ROOT)
    host.ExecutionStateStore(db)
    host.ApprovalStore(db.parent / "approvals.db")
    monkeypatch.setattr(chat.n, "verify_checkout", lambda *a: True)
    monkeypatch.setattr(chat.n, "git_text", lambda *a: "a" * 40)
    auth = state.parent / "auth"
    auth.mkdir(mode=0o700)
    (auth / "auth.json").touch(mode=0o600)
    monkeypatch.setattr(host, "_environment", lambda root: (auth, "/usr/bin/false"))
    monkeypatch.setattr(chat, "documents", lambda root, wid: [])
    grants = runtime_grant_path(ROOT)
    grants.parent.mkdir(parents=True, exist_ok=True)
    grants.write_text(json.dumps(dict(version="1.0.0", grants=[], authorization=dict(
        authorizing_party="human_operator", authorized_on="2026-12-29", authorization_record="fixture",
        purpose="Synthetic advisory chat", exclusions=["writes"]))))
    grants.chmod(0o600)
    launches = []
    event = dict(type="turn.completed", usage=dict(
        input_tokens=512, cached_input_tokens=200, output_tokens=40, reasoning_output_tokens=21))

    def run(argv, **kwargs):
        launches.append(argv)
        answer = dict(reply="Compare transaction isolation.", summary="Trade-offs.",
                      citations=[], consult="Mary", brief="")
        Path(argv[-2]).write_text(json.dumps(answer))
        return SimpleNamespace(returncode=0, stdout=json.dumps(event))

    monkeypatch.setattr(host, "CodexCLIAdapter", lambda **kw: CodexCLIAdapter(runner=run, **kw))

    def call(action, **kwargs):
        return chat.control(ROOT, action, dict(workspace="alpha", **kwargs))

    def events():
        with sqlite3.connect(db) as conn:
            return [json.loads(s) for s, in conn.execute("SELECT payload_json FROM usage_event_keys ORDER BY rowid")]

    return SimpleNamespace(call=call, launches=launches, events=events, event=event)


def test_mixed_session_single_allowance_and_central_accounting(console):
    call = console.call
    pre = call("preview", sol=True, calls=2)
    assert pre["routes"]["sol"]["model"] == host.SOL
    assert pre["budget"] == host.BUDGET and "subscription" in pre["scope"] and host.SOL in pre["scope"]
    sid = call("open", ticket=pre["ticket"])["session_id"]
    assert call("history")["sessions"][0]["sol_status"] == "authorised"
    assert not console.launches
    result = call("send", session_id=sid, turn=1, message="@Aharon compare SQLite and CSV")
    assert result["entry"]["speaker"] == "Aharon" and result["provider_invocations"] == 1
    argv, = console.launches
    assert argv[argv.index("--model") + 1] == host.SOL
    assert "--ignore-user-config" in argv and "read-only" in argv and "mcp_servers={}" in argv
    start, finish = console.events()
    assert start["attempt_id"] == finish["attempt_id"]
    assert start["status"] == "started" and finish["status"] == "succeeded"
    assert finish["execution_id"] == result["entry"]["provider_execution_id"]
    assert finish["task_id"] == sid + "-01" and finish["workflow_id"] == "adam.intake"
    assert (finish["model"], finish["provider"], finish["transport"], finish["billing_type"],
            finish["agent_id"], finish["workspace_id"]) == (host.SOL, "openai", "cli", "subscription", "aharon", "alpha")
    assert finish["cost_amount"] is None and finish["fallback_reason"] is None
    assert [finish[k+"_tokens"] for k in ("input","cached","output","reasoning")] == [512,200,40,21]
    from engine.observability import central_observability
    totals = central_observability(ROOT)
    assert totals["overall"]["attempts"] == totals["daily"][0]["agents"]["aharon"]["succeeded"] == 1
    call("send", session_id=sid, turn=2, message="@Adam next?")
    assert "--model" not in console.launches[1]
    with pytest.raises(ValueError, match="turn_budget_exhausted"):
        call("send", session_id=sid, turn=3, message="@Aharon again?")
    assert len(console.launches) == 2


def test_no_implicit_upgrade_or_tampered_review(console, inventory):
    call = console.call
    inventory()
    with pytest.raises(ValueError, match="sol_route_unavailable"):
        call("preview", sol=True)
    pre = call("preview")
    assert set(pre["routes"]) == {"luna"}
    inventory(SOL)
    with pytest.raises(ValueError, match="preview_changed"):
        call("open", ticket=dict(pre["ticket"], sol=True))
    sid = call("open", ticket=pre["ticket"])["session_id"]
    for extra in (dict(sol=True), dict(model=host.SOL), dict(provider="openai"), {}):
        with pytest.raises(ValueError, match="unexpected_chat_fields|chat_route_unavailable"):
            call("send", session_id=sid, turn=1, message="@Aharon hello", **extra)
    with pytest.raises(ValueError, match="invalid_sol_choice"):
        call("preview", sol=1)
    assert call("history")["sessions"][0]["next_turn"] == 1
    assert not console.launches


@pytest.mark.parametrize("change", [
    dict(max_seconds=119), dict(max_output_tokens=1), dict(max_input_tokens=True),
    dict(available=False), dict(authorised=1), dict(billing="metered"), dict(transport="api"),
    dict(provider="codex"), dict(profile="luna"), dict(capabilities=["generate_structured"]),
    dict(model="unknown"), dict(extra=True),
])
def test_wrong_inventory_fails_closed(inventory, change):
    inventory(dict(SOL, **change))
    with pytest.raises(ValueError, match="sol_route_unavailable"):
        host._sol_candidate(ROOT)


def test_private_inventory_and_general_exclusion(inventory):
    path = inventory(SOL)
    assert host._inventory(ROOT).model == LUNA["model"]
    cfg = json.loads((ROOT / "config/providers.json").read_text())
    assert not host.load_machine_models([SOL], cfg)
    path.chmod(0o644)
    with pytest.raises(ValueError, match="sol_route_unavailable"):
        host._sol_candidate(ROOT)
    inventory(SOL, SOL)
    with pytest.raises(ValueError, match="sol_route_unavailable"):
        host._sol_candidate(ROOT)


def test_drift_and_revoke(console, inventory):
    call = console.call
    pre = call("preview", sol=True)
    inventory(dict(SOL, max_seconds=200))
    with pytest.raises(ValueError, match="preview_changed"):
        call("open", ticket=pre["ticket"])
    sid = call("open", ticket=call("preview", sol=True)["ticket"])["session_id"]
    inventory(SOL)
    assert call("history")["sessions"][0]["sol_status"] == "renew"
    with pytest.raises(ValueError, match="chat_source_changed"):
        call("send", session_id=sid, turn=1, message="@Aharon hello")
    call("stop", session_id=sid)
    with pytest.raises(ValueError, match="expired_or_revoked"):
        call("send", session_id=sid, turn=1, message="@Aharon hello")
    assert not console.launches


@pytest.mark.parametrize("signal", [
    dict(response={"model":"substitute"}), dict(type="model.fallback"), dict(type="turn.failed"),
    dict(usage={}), dict(usage=dict(input_tokens=16385, output_tokens=12))
])
def test_failed_provider_never_replays(console, signal):
    call = console.call
    console.event.update(signal)
    sid = call("open", ticket=call("preview", sol=True)["ticket"])["session_id"]
    with pytest.raises(ValueError, match="provider_or_budget_blocked"):
        call("send", session_id=sid, turn=1, message="@Aharon hello")
    assert call("history")["sessions"][0]["paused"]
    with pytest.raises(ValueError, match="turn_already_reserved"):
        call("send", session_id=sid, turn=1, message="@Aharon hello")
    assert len(console.launches) == 1
    assert [e["status"] for e in console.events()] == ["started", "failed"]


def test_explicit_deny_still_dominates_session(console, monkeypatch):
    call = console.call
    sid = call("open", ticket=call("preview", sol=True)["ticket"])["session_id"]
    original = host.LazyGrantStore.grant_sets_for

    def deny(store, **selectors):
        layers = original(store, **selectors)
        if selectors["permission"] == "ai.invoke" and selectors["principal"] == "architecture":
            layers["agent"].append(dict(selectors, effect="deny"))
        return layers

    monkeypatch.setattr(host.LazyGrantStore, "grant_sets_for", deny)
    with pytest.raises(ValueError, match="exact_semantic_approval_and_grants_required"):
        call("send", session_id=sid, turn=1, message="@Aharon propose an approach")
    assert not console.launches and not call("history")["messages"]


def test_execution_plan_cannot_be_changed_after_reservation(console, monkeypatch):
    call = console.call
    sid = call("open", ticket=call("preview", sol=True)["ticket"])["session_id"]
    execute = host.execute

    def tamper(plan, **kw):
        plan["payload"]["model"] = "subscription-default"
        return execute(plan, **kw)

    monkeypatch.setattr(host, "execute", tamper)
    with pytest.raises(ValueError, match="semantic_preview_changed"):
        call("send", session_id=sid, turn=1, message="@Aharon hello")
    assert not console.launches and not call("history")["messages"]


def test_policy_floor_cannot_be_downgraded(inventory):
    policy = json.loads((ROOT / "config/model-routing.json").read_text())
    policy["agents"]["aharon"][0] = "astra"
    with pytest.raises(ValueError, match="chat_route_unavailable"):
        chat.advisory_route("sample", "Aharon", policy, host._sol_candidate(ROOT))


@pytest.mark.parametrize("change", ["provider", "cli", "authorisation", "scope", "context"])
def test_policy_limits(inventory, tmp_path, change):
    policy = json.loads((ROOT / "config/providers.json").read_text())
    provider = policy["providers"]["openai"]
    spec = provider["models"][host.SOL]
    if change == "provider":
        provider["enabled"] = False
    elif change == "cli":
        provider["transports"]["cli"]["enabled"] = False
    elif change == "authorisation":
        spec["requires_separate_authorization"] = False
    elif change == "scope":
        spec["owner_conversation_cli"]["principal"] = "intake"
    else:
        policy["budget_policy"]["max_cli_context_bytes"] = 1
    root = tmp_path / "controller"
    (root / "config").mkdir(parents=True)
    (root / "config/providers.json").write_text(json.dumps(policy))
    with pytest.raises(ValueError, match="sol_route_unavailable"):
        host._sol_candidate(root)

def test_auth_metadata_change_requires_review(console):
    pre = console.call("preview", sol=True)
    auth, _ = host._environment(ROOT)
    (auth / "auth.json").write_text("{}")
    with pytest.raises(ValueError, match="preview_changed"):
        console.call("open", ticket=pre["ticket"])
    assert not console.launches


def test_process_policy_rejects_wrong_model_or_worktree(inventory, tmp_path):
    worktree = tmp_path.resolve()
    for target, model in ((worktree, "subscription-default"), (worktree.parent, host.SOL)):
        argv = host.build_exec_argv("/usr/bin/false", worktree, model, "job:1")
        with pytest.raises(ValueError, match="semantic_process_scope_changed"):
            host._process_policy(ROOT, worktree, worktree, "/usr/bin/false", host.SOL,
                                 "job", argv, target, (Path(argv[-2]),), lambda: True)


def test_all_ten_agents_share_one_reviewed_allowance_and_usage(console):
    from engine.session_usage import report
    from engine.conversation import ROLES
    expected = {"Adam", "Mary", "Aharon", "David", "Idris", "Noah", "Solomon", "Moshe", "Khwarizmi", "Sarratum"}
    assert set(ROLES) == expected
    preview = console.call("preview", sol=True, calls=10)
    sid = console.call("open", ticket=preview["ticket"])["session_id"]
    assert report(ROOT, sid)["status"] == "unavailable"
    for i, name in enumerate(ROLES, 1):
        result = console.call("send", session_id=sid, turn=i, message=f"@{name} compare options")
        assert result["entry"]["speaker"] == name and result["provider_invocations"] == 1
        before, after = console.events()[-2:]
        assert before["status"] == "started" and after["status"] == "succeeded"
        for event in (before, after):
            assert event["task_id"] == f"{sid}-{i:02}" and event["agent_id"] == name.lower()
            assert event["attempt_id"] == before["attempt_id"]
        assert after["model"] == (host.SOL if name == "Aharon" else LUNA["model"])
    with pytest.raises(ValueError,match="turn_budget_exhausted"):
        console.call("send", session_id=sid, turn=11, message="@Mary extra turn")
    assert len(console.launches)==10 and len(console.events())==20
    summary = report(ROOT, sid)
    assert summary["status"]=="paired" and summary["attempts"]==10
    assert summary["overall"]["metrics"]["input_tokens"]["known_total"]==5120
    assert {k for row in summary["daily"] for k in row["agents"]}=={k.lower() for k in expected}
    assert "compare options" not in str(summary) and sid not in str(summary)
    assert report(ROOT,"adam-"+"f"*20)["status"]=="unavailable"
    with pytest.raises(ValueError,match="invalid_chat_session"):
        report(ROOT,sid+"%")
    with sqlite3.connect(host.shared_state_database(ROOT)) as db:
        db.execute("DELETE FROM usage_event_keys WHERE rowid=(SELECT max(rowid) FROM usage_event_keys)")
    assert report(ROOT,sid)["status"]=="incomplete"

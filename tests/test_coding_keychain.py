"""RIG-0024.24 AC5. No live Keychain, provider, login, or network."""
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from engine import dispatch, machine_policy
from engine.approvals import ApprovalStore
from engine.permissions import PermissionDecision
from tests import test_ai_dispatch_scope as scope_fixture
from tests import test_ai_execute_coding_task as coding_fixture
from tools.ai import execute_coding_task as coding

pytestmark = [pytest.mark.integration, pytest.mark.skipif(os.name != "posix", reason="private POSIX state")]
KEY = "fake-private-value-never-use"
OPTION = "coding_api_credentials"


def save(root, action, options):
    review = machine_policy.change(root, action, options)
    return machine_policy.change(root, action, options, review["digest"])


@pytest.fixture
def host(tmp_path, monkeypatch):
    work = tmp_path.resolve()
    root, state = work / "controller", work / "private"
    (root / "config").mkdir(parents=True)
    config = json.loads((coding.ROOT / "config/providers.json").read_text())
    config["providers"]["openai"]["transports"]["api"]["enabled"] = True
    (root / "config/providers.json").write_text(json.dumps(config))
    monkeypatch.setattr(coding, "ROOT", root)
    monkeypatch.setattr(dispatch, "ROOT", root)
    monkeypatch.setattr(machine_policy, "ROOT", root)
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR", str(state))
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-forbidden-fallback")
    monkeypatch.setattr(coding, "_macos", lambda: True)
    request = scope_fixture._payload(work)
    request = {**coding_fixture._payload(Path(request["repository_path"]), Path(request["worktree_path"])),
               **request, "transport_mode": "api_only"}
    request["budget"].update(max_retries=2, timeout_seconds=120)
    scopes = dispatch._ai_coding_permission_scopes(request)
    assert scopes and scopes["ai.invoke"]["transport"] == "api"
    calls = []
    controls = dict(allowed=True, key=KEY, effect=None, cancelled=False)

    class Backend:
        def get_password(self, service, account):
            calls.append((service, account))
            if controls["effect"]:
                controls["effect"]()
            return controls["key"]

    # Never import any installed keyring package, including on actual Mac test hosts.
    monkeypatch.setitem(sys.modules, "keyring", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "keyring.backends", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "keyring.backends.macOS", SimpleNamespace(Keyring=Backend))

    class Adapter:
        def __init__(self, *, api_key):
            calls.append("adapter")
            assert api_key == KEY

        def count_input_tokens(self, payload, **kwargs):
            calls.append("count")
            assert KEY not in json.dumps(payload)
            return 10

        def invoke(self, payload, **kwargs):
            calls.append("invoke")
            assert KEY not in json.dumps(payload)
            return dict(output=dict(summary="no changes", changes=[]),
                        usage=dict(input_tokens=10, output_tokens=2, cached_tokens=0, reasoning_tokens=0))

    monkeypatch.setattr(coding, "OpenAIResponsesAdapter", Adapter)
    context = dict(_trusted_permission_scopes=scopes,
                   _trusted_cancel_check=lambda token: controls["cancelled"],
                   _trusted_permission_check=lambda *_: PermissionDecision(controls["allowed"], "fixture"))
    save(root, "setup", {OPTION: "macos_keychain"})
    (state / "state").mkdir(mode=0o700)
    store = ApprovalStore(state / "state/approvals.db")
    resource = {name: request[name] for name in ("execution_id", "provider", "model", "workflow_id",
                                                 "workspace_id", "task_id")}
    resource.update(transport="api", edit_scope=json.dumps(request["edit_scope"], separators=(",", ":")))
    store.record(dict(approval_ref=request["approval_id"], principal="development", action="ai.execute_coding",
                      approval_kind="workflow_continuation", resource=resource, fingerprint="a" * 64,
                      source_fingerprint="b" * 64, target_fingerprint="c" * 64, approved_by="human-fixture",
                      rationale="A disposable coding approval", created_at="2020-01-01T00:00:00Z",
                      expires_at="2099-01-01T00:00:00Z"))
    return SimpleNamespace(**locals())


def test_fixed_lookup_only_after_approval_and_no_logged_secrets(host, capsys):
    result = coding.run(host.request, host.context)
    assert result["ai_invocations"] == 1 and result["error_code"] == "implementation_no_changes", result
    lookup = ("Automation Rig OpenAI", "openai-api")
    assert host.calls == [lookup, "adapter", "count", lookup, "adapter", "invoke"]
    assert KEY not in json.dumps(result)
    assert KEY not in str(capsys.readouterr())
    assert all(KEY.encode() not in path.read_bytes() for path in host.state.rglob("*") if path.is_file())


@pytest.mark.parametrize("blocked", ["disabled", "missing_approval", "permission", "alias", "cancelled",
                                     "platform", "subscription", "auto", "api_off", "drift"])
def test_preflight_fails_without_access(host, blocked, monkeypatch):
    if blocked == "disabled":
        save(host.root, "set", {OPTION: "disabled"})
    elif blocked == "missing_approval":
        host.request["approval_id"] = "absent"
    elif blocked == "permission":
        host.controls["allowed"] = False
    elif blocked == "alias":
        host.scopes["network.external"]["origin"] = "https://unapproved.invalid"
    elif blocked == "cancelled":
        host.controls["cancelled"] = True
    elif blocked == "platform":
        monkeypatch.setattr(coding, "_macos", lambda: False)
    elif blocked == "subscription":
        host.request.update(model="subscription-default", transport_mode="cli_only")
    elif blocked == "auto":
        host.request["transport_mode"] = "auto"
    elif blocked == "api_off":
        host.config["providers"]["openai"]["transports"]["api"]["enabled"] = False
        (host.root / "config/providers.json").write_text(json.dumps(host.config))
    else:
        (host.state / "machine-id").write_text("changed")
        (host.state / "machine-id").chmod(0o600)
    result = coding.run(host.request, host.context)
    assert result["ai_invocations"] == 0 and result["status"] != "succeeded"
    assert host.calls == []


@pytest.mark.parametrize("failure", ["missing", "backend", "invalid", "policy", "revoked", "candidate", "cancel"])
def test_no_fallback_on_error_or_change_during_os_prompt(host, failure, capsys):
    def mutate():
        if failure == "missing":
            host.controls["key"] = None
        elif failure == "backend":
            raise RuntimeError(KEY)
        elif failure == "invalid":
            host.controls["key"] = KEY + "\n"
        elif failure == "policy":
            save(host.root, "set", {OPTION: "disabled"})
        elif failure == "candidate":
            (Path(host.request["repository_path"]) / ".git/worktrees/candidate/HEAD").write_text("changed")
        elif failure == "cancel":
            host.controls["cancelled"] = True
        else:
            host.controls["allowed"] = False
    host.controls["effect"] = mutate
    result = coding.run(host.request, host.context)
    assert result["ai_invocations"] == 0 and result["error_code"] == "input_token_count_unavailable"
    assert host.calls == [("Automation Rig OpenAI", "openai-api")]
    assert KEY not in json.dumps(result) and KEY not in str(capsys.readouterr())


def test_machine_review_is_reference_only_and_rollback_keeps_history(host, capsys):
    for bad in ("keychain", "environment", None, KEY, {}):
        with pytest.raises(ValueError):
            machine_policy.change(host.root, "set", {OPTION: bad})
    assert machine_policy.main(["set", "--coding-api-credentials", "disabled"]) == 0
    review = json.loads(capsys.readouterr().out)
    assert machine_policy.resolve(host.root)["settings"][OPTION] == "macos_keychain"
    assert machine_policy.main(["set", "--coding-api-credentials", "disabled",
                                "--confirm", review["digest"]]) == 0
    assert machine_policy.inspect(host.root)["settings"][OPTION] == "disabled"
    assert save(host.root, "rollback", {})["settings"][OPTION] == "macos_keychain"
    assert host.calls == []

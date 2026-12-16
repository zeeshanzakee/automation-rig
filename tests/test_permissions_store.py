"""Tests for the read-only, exact-scope runtime grant store."""

from pathlib import Path
from copy import deepcopy
from datetime import datetime, timezone
import json

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from engine.grants import GrantStoreError, load_grant_store
from engine.permissions import evaluate_permission
from engine.registry import ROOT


def test_store_and_all_grants_validate_against_approved_contracts(fixture_store):
    store = fixture_store
    schema = json.loads((ROOT / "contracts/permission-grant.v1.schema.json").read_text())
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    assert len(store.grants) == 9
    assert all(validator.is_valid(grant) for grant in store.grants)
    assert store.authorization["authorizing_party"] == "human_operator"
    assert all("*" not in json.dumps(grant) for grant in store.grants)


def test_assurance_grant_is_read_only_and_bound_to_generic_planning_workflow(fixture_store):
    store = fixture_store
    scope = {"resource": "delivery", "workspace_id": "rig-build", "milestone_id": "MS-0.1.1-ASSURE"}
    selector = {"principal": "delivery", "workflow": "david.plan_next", "workspace": "rig-build"}
    levels = store.grant_sets_for(**selector, permission="delivery.plan", scope=scope)

    assert [grant["grant_id"] for grant in levels["agent"]] == ["david-assure-milestone-plan"]
    assert all(not grants for grants in store.grant_sets_for(
        **selector, permission="git.merge", scope=scope,
    ).values())
    assert all(not grants for grants in store.grant_sets_for(
        **{**selector, "workflow": "improve_rig"}, permission="delivery.plan", scope=scope,
    ).values())


def test_david_self_plan_grant_is_exact_read_only_and_expires(fixture_store):
    store = fixture_store
    scope = {
        "resource": "delivery",
        "workspace_id": "rig-build",
        "milestone_id": "MS-0.1.1-SELF",
    }
    grants = store.grant_sets_for(
        principal="delivery", workflow="david.plan_self_development", workspace="rig-build",
        permission="delivery.plan", scope=scope,
    )

    assert all(len(grants[layer]) == 1 for layer in ("agent", "workflow", "workspace"))
    grant = grants["agent"][0]
    assert grant["grant_id"] == "david-self-plan"
    assert grant["validity"]["expires_at"] == "2027-01-08T23:59:59Z"
    assert "human operator authorization" in grant["provenance"].lower()
    assert store.grant_sets_for(
        principal="delivery", workflow="david.plan_self_development", workspace="rig-build",
        permission="delivery.plan",
        scope={"resource": "delivery", "workspace_id": "rig-build", "milestone_id": "MS-0.1.1-ADAM"},
    ) == {"agent": [], "workflow": [], "workspace": []}
    assert not any(grant["permission"] in {"backlog.write", "git.write", "network.access", "ai.invoke", "permission.admin"} for grant in store.grants)


def test_david_self_backlog_read_grant_is_exact_and_milestone_scoped(fixture_store):
    store = fixture_store
    scope = {
        "resource": "backlog",
        "workspace_id": "rig-build",
        "milestone_id": "MS-0.1.1-SELF",
    }
    grants = store.grant_sets_for(
        principal="delivery", workflow="david.plan_self_development", workspace="rig-build",
        permission="backlog.read", scope=scope,
    )
    assert all(len(grants[layer]) == 1 for layer in ("agent", "workflow", "workspace"))
    grant = grants["agent"][0]
    assert grant["grant_id"] == "david-self-backlog-read"
    assert grant["validity"]["expires_at"] == "2027-01-08T23:59:59Z"
    assert "human operator authorization" in grant["provenance"].lower()
    assert store.grant_sets_for(
        principal="delivery", workflow="david.plan_self_development", workspace="rig-build",
        permission="backlog.read",
        scope={"resource": "backlog", "workspace_id": "rig-build", "milestone_id": "MS-0.1.1-ADAM"},
    ) == {"agent": [], "workflow": [], "workspace": []}


def test_david_self_backlog_read_grant_expires_and_denies_after_authorized_window(fixture_store):
    store = fixture_store
    scope = {"resource": "backlog", "workspace_id": "rig-build", "milestone_id": "MS-0.1.1-SELF"}
    decision = evaluate_permission(
        principal="delivery", workflow="david.plan_self_development", workspace="rig-build",
        permission="backlog.read", scope=scope,
        grant_sets=store.grant_sets_for(
            principal="delivery", workflow="david.plan_self_development", workspace="rig-build",
            permission="backlog.read", scope=scope,
        ),
        tool_registration={"id": "delivery.select_next_self", "status": "active", "permissions": ["backlog.read"]},
        now=datetime(2027, 1, 9, tzinfo=timezone.utc),
    )
    assert (decision.allowed, decision.reason_code) == (False, "grant_expired")


def test_grant_sets_require_exact_agent_workflow_workspace_permission_and_scope(fixture_store):
    store = fixture_store
    scope = {"resource": "backlog", "workspace_id": "rig-build"}
    grants = store.grant_sets_for(
        principal="delivery", workflow="david.plan_next", workspace="rig-build",
        permission="backlog.read", scope=scope,
    )
    assert all(len(grants[layer]) == 1 for layer in ("agent", "workflow", "workspace"))
    assert store.grant_sets_for(
        principal="intake", workflow="david.plan_next", workspace="rig-build",
        permission="backlog.read", scope=scope,
    ) == {"agent": [], "workflow": [], "workspace": []}
    assert store.grant_sets_for(
        principal="delivery", workflow="david.plan_next", workspace="other",
        permission="backlog.read", scope=scope,
    ) == {"agent": [], "workflow": [], "workspace": []}


def test_adam_request_schema_grant_matches_dispatchers_canonical_scope(fixture_store):
    from engine.dispatch import _TRUSTED_BINDINGS, _permission_scope

    scope = _permission_scope(_TRUSTED_BINDINGS["request.parse"], "filesystem.read", ROOT)
    assert scope is not None
    grants = fixture_store.grant_sets_for(
        principal="intake", workflow="adam.intake", workspace="rig-build",
        permission="filesystem.read", scope=scope,
    )
    assert all(len(grants[layer]) == 1 for layer in ("agent", "workflow", "workspace"))
    assert grants["agent"][0]["grant_id"] == "adam-request-schema-read"


def test_existing_permission_evaluator_denies_unmatched_grant_store_scope(fixture_store):
    store = fixture_store
    scope = {"resource": "backlog", "workspace_id": "other"}
    decision = evaluate_permission(
        principal="delivery", workflow="david.plan_next", workspace="other",
        permission="backlog.read", scope=scope,
        grant_sets=store.grant_sets_for(
            principal="delivery", workflow="david.plan_next", workspace="other",
            permission="backlog.read", scope=scope,
        ),
        tool_registration={"id":"delivery.select_next","status":"active","permissions":["backlog.read"]},
        now=datetime(2026,12,9,tzinfo=timezone.utc),
    )
    assert (decision.allowed, decision.reason_code) == (False, "grant_missing")


def test_store_rejects_invalid_or_duplicate_grant_records(tmp_path, grant_data):
    root = tmp_path
    (root / "contracts").mkdir()
    (root / "rig-build/architecture").mkdir(parents=True)
    (root / "rig-build/permissions").mkdir(parents=True)
    for name in ("permission-grant.v1.schema.json", "runtime-grant-store.v1.schema.json"):
        (root / "contracts" / name).write_bytes((ROOT / "contracts" / name).read_bytes())
    (root / "rig-build/architecture/permission-vocabulary.json").write_bytes(
        (ROOT / "rig-build/architecture/permission-vocabulary.json").read_bytes()
    )
    original = deepcopy(grant_data)
    original["grants"][1]["grant_id"] = original["grants"][0]["grant_id"]
    (root / "rig-build/permissions/runtime-grants.json").write_text(json.dumps(original))
    with pytest.raises(GrantStoreError, match="grant_inventory_invalid"):
        load_grant_store(root)


def test_grant_store_has_no_mutation_api(fixture_store):
    store = fixture_store
    assert not hasattr(store, "add_grant")
    assert not hasattr(store, "write")


@pytest.fixture
def current_grants(tmp_path, monkeypatch, grant_data):
    from engine.runtime_paths import runtime_grant_path
    from engine.grants import LazyGrantStore
    from engine.cli import _permission_check
    monkeypatch.setenv('AUTOMATION_RIG_STATE_DIR', str(tmp_path / 'trusted-state'))
    path = runtime_grant_path(ROOT)
    path.parent.mkdir(parents=True, mode=0o700)
    data = deepcopy(grant_data)
    for grant in data['grants']:
        grant['validity'] = {'expires_at': '2099-01-01T00:00:00Z'}
    store = LazyGrantStore(ROOT)
    check = _permission_check(store, 'delivery', 'david.plan_self_development', 'rig-build')
    request = {'permission': 'delivery.plan',
        'scope': {'resource': 'delivery', 'workspace_id': 'rig-build', 'milestone_id': 'MS-0.1.1-SELF'},
        'tool_registration': {'id': 'delivery.select_next_self', 'status': 'active', 'permissions': ['delivery.plan']}}
    def replace(value):
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(value))
        temporary.chmod(0o600)
        temporary.replace(path)
    return path, data, store, check, request, replace


def test_lazy_grants_no_initial_read_and_cache_reuse(current_grants):
    path, data, store, check, request, replace = current_grants
    assert not path.exists() and store.reload_count == 0
    replace(data)
    assert check(request).allowed
    for _ in range(20):
        assert check(request).allowed
    assert store.reload_count == 1


def test_lazy_grants_revoke_restore_and_unrelated_changes(current_grants):
    path, data, store, check, request, replace = current_grants
    replace(data)
    assert check(request).allowed
    unrelated = deepcopy(data)
    unrelated['grants'] = [g for g in unrelated['grants'] if g['grant_id'] != 'adam-request-schema-read']
    replace(unrelated)
    assert check(request).allowed
    revoked = deepcopy(unrelated)
    revoked['grants'] = [g for g in revoked['grants'] if g['grant_id'] != 'david-self-plan']
    replace(revoked)
    assert not check(request).allowed
    replace(data)
    assert check(request).allowed and store.reload_count == 4


def test_lazy_grants_new_deny_and_exact_scope(current_grants):
    _, data, store, check, request, replace = current_grants
    replace(data)
    assert check(request).allowed
    broad = deepcopy(request)
    broad['scope']['milestone_id'] = 'MS-OTHER'
    assert not check(broad).allowed
    deny = deepcopy(next(g for g in data['grants'] if g['grant_id'] == 'david-self-plan'))
    deny.update(grant_id='test-explicit-deny', effect='deny')
    data['grants'].append(deny)
    replace(data)
    assert check(request).reason_code == 'explicit_deny'


def test_lazy_grants_expiry_without_inventory_reload(current_grants, monkeypatch):
    import engine.permissions as permissions
    from datetime import datetime as real_datetime
    _, data, store, check, request, replace = current_grants
    class Clock(real_datetime):
        current = real_datetime(2026, 12, 12, tzinfo=timezone.utc)
        @classmethod
        def now(cls, tz=None):
            return cls.current
    monkeypatch.setattr(permissions, 'datetime', Clock)
    replace(data)
    assert check(request).allowed
    Clock.current = real_datetime(2099, 1, 2, tzinfo=timezone.utc)
    assert check(request).reason_code == 'grant_expired'
    assert store.reload_count == 1


@pytest.mark.parametrize('failure', ['deleted', 'corrupt', 'unreadable', 'symlink'])
def test_lazy_grants_never_fall_back_to_previous_allow(current_grants, failure):
    path, data, store, check, request, replace = current_grants
    replace(data)
    assert check(request).allowed
    if failure == 'deleted':
        path.unlink()
    elif failure == 'corrupt':
        path.write_text('not JSON')
    elif failure == 'unreadable':
        path.chmod(0)
    else:
        other = path.with_suffix('.other'); path.rename(other); path.symlink_to(other)
    assert not check(request).allowed
    assert store.reload_count == 1


def test_lazy_grants_operational_state_not_source_or_inherited(current_grants, tmp_path):
    from engine.evidence import source_fingerprint
    from engine.runtime_paths import runtime_grant_path
    import subprocess
    path, data, store, check, request, replace = current_grants
    repo = tmp_path / 'other-checkout'; repo.mkdir()
    subprocess.run(['git', 'init', '-q', str(repo)], check=True)
    (repo / 'source.py').write_text('x = 1\n')
    before = source_fingerprint(repo)
    replace(data)
    assert check(request).allowed
    other = runtime_grant_path(repo)
    assert other != path and not other.exists()
    other.parent.mkdir(parents=True)
    other.write_text(json.dumps(data))
    assert source_fingerprint(repo) == before


def test_lazy_grants_missing_store_does_not_read_legacy(tmp_path, monkeypatch, grant_data):
    import shutil
    from engine.grants import LazyGrantStore
    from engine.cli import _permission_check
    from engine.runtime_paths import runtime_grant_path
    root = tmp_path / "synthetic-legacy-checkout"
    shutil.copytree(ROOT / "contracts", root / "contracts")
    vocabulary = root / "rig-build/architecture/permission-vocabulary.json"
    vocabulary.parent.mkdir(parents=True)
    shutil.copy2(ROOT / "rig-build/architecture/permission-vocabulary.json", vocabulary)
    legacy = root / "rig-build/permissions/runtime-grants.json"
    legacy.parent.mkdir(parents=True)
    for grant in grant_data["grants"]:
        grant["validity"] = {"expires_at": "2099-01-01T00:00:00Z"}
    legacy.write_text(json.dumps(grant_data))
    # Demonstrate this is a usable legacy inventory before testing no fallback.
    assert len(load_grant_store(root).grants) == 9
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR", str(tmp_path / "isolated-state"))
    store = LazyGrantStore(root)
    check = _permission_check(store, "delivery", "david.plan_self_development", "rig-build")
    request = {"permission": "delivery.plan", "scope": {"resource": "delivery", "workspace_id": "rig-build", "milestone_id": "MS-0.1.1-SELF"}, "tool_registration": {"id": "delivery.select_next_self", "status": "active", "permissions": ["delivery.plan"]}}
    assert not runtime_grant_path(root).exists()
    assert check(request).reason_code == "grant_store_unavailable"
    assert store.reload_count == 0


def test_lazy_grants_atomic_replacement_detected_even_with_same_mtime(current_grants):
    import os
    path, data, store, check, request, replace = current_grants
    replace(data)
    assert check(request).allowed
    original = path.stat()
    grant = next(g for g in data['grants'] if g['grant_id'] == 'david-self-plan')
    grant['effect'] = 'deny '  # Same length as allow; invalid inventory must deny.
    replace(data)
    os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert path.stat().st_size == original.st_size
    assert not check(request).allowed


def test_lazy_grants_refuses_inventory_changed_while_loading(current_grants, monkeypatch):
    import engine.grants as grants_module
    _, data, store, check, request, replace = current_grants
    replace(data)
    original_loader = grants_module.load_grant_store
    def replacing_loader(*args, **kwargs):
        loaded = original_loader(*args, **kwargs)
        # Trusted operator replaces inventory while validation is underway.
        altered = deepcopy(data)
        altered['grants'] = [g for g in altered['grants'] if g['grant_id'] != 'david-self-plan']
        replace(altered)
        return loaded
    monkeypatch.setattr(grants_module, 'load_grant_store', replacing_loader)
    assert check(request).reason_code == 'grant_store_changed_during_read'
    assert store.reload_count == 0
    monkeypatch.setattr(grants_module, 'load_grant_store', original_loader)
    assert not check(request).allowed


def test_operator_envelope_provisions_exact_live_grants_and_revocation(tmp_path, monkeypatch):
    from engine.approvals import ApprovalStore
    from engine.evidence import source_fingerprint
    from engine.grants import envelope_fingerprint, provision_operating_envelope, LazyGrantStore
    import engine.grants as module
    path = tmp_path / 'external/permissions/runtime-grants.json'
    monkeypatch.setattr(module, 'runtime_grant_path', lambda root:path)
    (tmp_path/'external').mkdir()
    store = ApprovalStore(tmp_path/'external/approvals.sqlite')
    scope={'resource':'filesystem','path':str(ROOT/'contracts')}
    envelope={'session_id':'fixture-session','workspace_id':'rig-build',
      'source_fingerprint':source_fingerprint(ROOT)['digest'],'target_fingerprint':'b'*64,
      'expires_at':'2099-01-01T00:00:00Z','workspace_root':str(tmp_path),'worktree_root':str(tmp_path/'candidates'),
      'task_allowlist':['RIG-0020.5'],'milestone_allowlist':['MS-0.2'],
      'limits':{'max_stories':3,'max_duration_seconds':60,'max_provider_invocations':0,'max_input_tokens':0,
                'max_output_tokens':0,'paid_api_fallback':False,'max_retries':0},
      'capabilities':[{'principal':'delivery','workflow':'fixture','permission':'filesystem.read',
                       'scope':scope,'effect':'allow','approval_ref':'fixture-capability'}],
      'stop_conditions':['authority_absent','envelope_exhausted']}
    def approvals(env, prefix):
        digest=envelope_fingerprint(env)
        base={'approval_kind':'permission_grant','fingerprint':digest,'source_fingerprint':env['source_fingerprint'],
          'target_fingerprint':env['target_fingerprint'],'approved_by':'fixture-operator','rationale':'Isolated fixture only',
          'created_at':'2020-01-01T00:00:00Z','expires_at':'2099-01-02T00:00:00Z'}
        cap=env['capabilities'][0]
        for ref,principal,action,resource in [(prefix,'operator_runtime','filesystem.write',
          {'resource':'runtime_grants','session_id':env['session_id'],'path':str(path)}),
          (cap['approval_ref'],cap['principal'],cap['permission'],cap['scope'])]:
            assert store.record({**base,'approval_ref':ref,'principal':principal,'action':action,'resource':resource}).status=='stored'
    approvals(envelope,'fixture-install')
    result=provision_operating_envelope(envelope,approval_ref='fixture-install',approval_store=store)
    assert result['status']=='provisioned'
    assert Path(result['receipt']).is_file()
    lazy=LazyGrantStore(ROOT)
    def decision(fp):
        sets=lazy.grant_sets_for(principal='delivery',workflow='fixture',workspace='rig-build',permission='filesystem.read',scope=scope)
        return evaluate_permission(principal='delivery',workflow='fixture',workspace='rig-build',permission='filesystem.read',scope=scope,
          grant_sets=sets,tool_registration={'id':'schema.validate','status':'active','permissions':['filesystem.read']},
          approval_repository=store,approval_required=True,fingerprint=fp)
    assert decision(envelope_fingerprint(envelope)).allowed
    denied=deepcopy(envelope);denied['session_id']='fixture-revoke';denied['capabilities'][0].update(effect='deny',approval_ref='fixture-deny')
    approvals(denied,'fixture-revoke-install')
    provision_operating_envelope(denied,approval_ref='fixture-revoke-install',approval_store=store)
    assert not decision(envelope_fingerprint(envelope)).allowed
    assert len(load_grant_store(ROOT,inventory_path=path).grants)==2
    assert lazy.reload_count==2
    # Broadened scopes do not borrow the operator's original exact endorsement.
    changed=deepcopy(envelope);changed['capabilities'][0]['scope']['path']=str(tmp_path)
    before=path.read_bytes()
    with pytest.raises(GrantStoreError):
        provision_operating_envelope(changed,approval_ref='fixture-install',approval_store=store)
    assert path.read_bytes()==before


def test_one_operator_envelope_approval_covers_exact_capabilities(tmp_path,monkeypatch):
    from engine.approvals import ApprovalStore
    from engine.evidence import source_fingerprint
    from engine.grants import envelope_fingerprint,provision_operating_envelope,release_operating_envelope,LazyGrantStore
    import engine.grants as module
    path=tmp_path/'protected/permissions/runtime-grants.json'
    monkeypatch.setattr(module,'runtime_grant_path',lambda root:path)
    path.parent.mkdir(parents=True)
    store=ApprovalStore(tmp_path/'protected/approvals.db')
    scope={'resource':'filesystem','path':str(ROOT/'contracts')}
    env={'session_id':'one-approval','workspace_id':'rig-build','approval_mode':'envelope',
         'source_fingerprint':source_fingerprint(ROOT)['digest'],'target_fingerprint':'b'*64,
         'expires_at':'2099-01-01T00:00:00Z','workspace_root':str(tmp_path),'worktree_root':str(tmp_path/'candidates'),
         'task_allowlist':['RIG-0020.5'],'milestone_allowlist':['MS-0.2'],
         'limits':{'max_stories':1,'max_duration_seconds':60,'max_provider_invocations':0,'max_input_tokens':0,
                   'max_output_tokens':0,'paid_api_fallback':False,'max_retries':0},
         'capabilities':[{'principal':'delivery','workflow':'fixture','permission':p,'scope':scope,
                          'effect':'allow','approval_ref':'owner-approval'} for p in ['filesystem.read','filesystem.discover']],
         'stop_conditions':['expiry']}
    fp=envelope_fingerprint(env)
    assert store.record({'approval_kind':'permission_grant','approval_ref':'owner-approval','fingerprint':fp,
        'source_fingerprint':env['source_fingerprint'],'target_fingerprint':env['target_fingerprint'],
        'principal':'operator_runtime','action':'filesystem.write','resource':{'resource':'runtime_grants','session_id':env['session_id'],'path':str(path)},
        'approved_by':'fixture-owner','rationale':'Exact finite envelope, no per-tool approval','created_at':'2020-01-01T00:00:00Z',
        'expires_at':'2099-01-02T00:00:00Z'}).status=='stored'
    receipt=provision_operating_envelope(env,approval_ref='owner-approval',approval_store=store)
    lazy=LazyGrantStore(ROOT)
    def decide(permission,resource=scope,when=None):
        sets=lazy.grant_sets_for(principal='delivery',workflow='fixture',workspace='rig-build',permission=permission,scope=resource)
        return evaluate_permission(principal='delivery',workflow='fixture',workspace='rig-build',permission=permission,scope=resource,
            grant_sets=sets,tool_registration={'id':'fixture','status':'active','permissions':['filesystem.read','filesystem.discover','filesystem.write']},
            approval_repository=store,approval_required=True,fingerprint=fp,now=when)
    assert decide('filesystem.read').allowed and decide('filesystem.discover').allowed
    assert not decide('filesystem.write').allowed
    assert not decide('filesystem.read',{'resource':'filesystem','path':str(tmp_path)}).allowed
    assert not decide('filesystem.read',when=datetime(2100,1,1,tzinfo=timezone.utc)).allowed
    original=path.read_bytes();raw=json.loads(original)
    raw['grants'][0]['scope']['path']=str(tmp_path)
    path.write_text(json.dumps(raw))
    with pytest.raises(GrantStoreError,match='envelope_grant_provenance_invalid'):
        load_grant_store(ROOT,inventory_path=path)
    path.write_bytes(original)
    assert release_operating_envelope(receipt['envelope_fingerprint'],receipt['grant_ids'])['status']=='released'
    assert not decide('filesystem.read').allowed

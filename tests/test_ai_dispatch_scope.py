from __future__ import annotations

from engine import dispatch


def _payload(tmp_path):
    workspace = tmp_path / "workspace"
    repository = workspace / "repo"
    worktree = workspace / "worktrees" / "candidate"
    (repository / ".git").mkdir(parents=True)
    (worktree / "src").mkdir(parents=True)
    (repository / ".git/HEAD").write_text("ref: refs/heads/main\n")
    git_dir = repository / ".git/worktrees/candidate"
    git_dir.mkdir(parents=True)
    (git_dir / "commondir").write_text("../..\n")
    (git_dir / "HEAD").write_text("ref: refs/heads/rig/rig-build/implementation/RIG-8.9\n")
    (worktree / ".git").write_text(f"gitdir: {git_dir}\n")
    (worktree / "src/module.py").write_text("candidate\n")
    return {
        "workspace_id": "rig-build", "workspace_root": str(workspace),
        "repository_path": str(repository), "worktree_path": str(worktree),
        "branch": "rig/rig-build/implementation/RIG-8.9", "task_id": "RIG-0008.9",
        "workflow_id": "improve_rig", "provider": "openai", "model": "gpt-6-luna",
        "edit_scope": ["src/module.py"],
        "budget": {"max_invocations": 3, "max_input_tokens": 30000, "max_output_tokens": 12000,
                   "timeout_seconds": 600},
    }


def test_ai_tool_has_exact_candidate_and_provider_scopes(tmp_path, monkeypatch):
    monkeypatch.delenv("AUTOMATION_RIG_STATE_DIR", raising=False)
    payload = _payload(tmp_path)
    payload["transport_mode"] = "api_only"
    scopes = dispatch._ai_coding_permission_scopes(payload)
    assert scopes is not None
    assert set(scopes) == set(dispatch._TRUSTED_BINDINGS["ai.execute_coding_task"]["permissions"]) - {"process.execute"}
    assert scopes["network.external"] == {
        "resource": "provider_endpoint", "provider": "openai", "origin": "https://api.openai.com",
        "paths": '["/v1/responses/input_tokens","/v1/responses"]'}
    assert payload["worktree_path"] in scopes["ai.execute_coding"]["worktree"]
    assert "module.py" in scopes["filesystem.write"]["paths"]
    assert scopes["telemetry.publish"]["path"].startswith(str(tmp_path)) is False


def test_ai_tool_scope_fails_closed_on_branch_or_path_mismatch(tmp_path, monkeypatch):
    monkeypatch.delenv("AUTOMATION_RIG_STATE_DIR", raising=False)
    payload = _payload(tmp_path)
    wrong_branch = {**payload, "branch": "rig/rig-build/other/RIG-8.9"}
    assert dispatch._ai_coding_permission_scopes(wrong_branch) is None
    traversal = {**payload, "edit_scope": ["../secret.txt"]}
    assert dispatch._ai_coding_permission_scopes(traversal) is None


def test_cli_dispatch_binds_exact_provider_destinations_and_process_permission(tmp_path,monkeypatch):
    monkeypatch.delenv('AUTOMATION_RIG_STATE_DIR',raising=False)
    payload=_payload(tmp_path)
    payload.update(model='subscription-default',transport_mode='cli_only')
    payload['budget']={"max_invocations":1,"max_input_tokens":1024,"max_output_tokens":256,"timeout_seconds":60}
    cli_scopes=dispatch._ai_coding_permission_scopes(payload)
    assert cli_scopes is not None
    assert cli_scopes['ai.invoke']['transport']=='cli'
    assert cli_scopes['ai.execute_coding']['transport']=='cli'
    assert cli_scopes['network.external']=={
        'resource':'provider_endpoint','provider':'openai','transport':'cli',
        'destinations':'["auth.openai.com:443","chatgpt.com:443"]'}
    assert cli_scopes['process.execute']=={
        'resource':'process','workspace_id':'rig-build','task_id':'RIG-0008.9','transport':'cli'}
    assert 'process.execute' in dispatch._TRUSTED_BINDINGS['ai.execute_coding_task']['permissions']
    wrong_model={**payload,'model':'gpt-6-luna'}
    assert dispatch._ai_coding_permission_scopes(wrong_model) is None
    scopes=dispatch._ai_coding_permission_scopes({**payload,'model':'gpt-6-luna','transport_mode':'api_only'})
    assert scopes['ai.invoke']['transport']=='api'
    assert scopes['ai.execute_coding']['transport']=='api'

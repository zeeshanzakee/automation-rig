import json
import os
from pathlib import Path
import stat
import subprocess

import pytest

from providers.codex_cli import (CLIExecutionError, CodexCLIAdapter,
                                 _artifact_directory, _private_artifact_directory,
                                 _read_private_json)


def test_codex_cli_uses_read_only_fixed_args_and_parses_structured_output(tmp_path):
    executable = tmp_path / "codex"
    executable.write_text("#!/bin/sh\nexit 0\n")
    executable.chmod(0o755)
    seen = {}

    def runner(argv, **kwargs):
        seen["argv"] = argv
        seen["kwargs"] = kwargs
        output = Path(argv[argv.index("--output-last-message") + 1])
        seen["output"] = output
        seen["schema"] = Path(argv[argv.index("--output-schema") + 1])
        seen["schema_mode"] = stat.S_IMODE(seen["schema"].stat().st_mode)
        output.write_text(json.dumps({"files": [{"path": "engine/a.py", "content": "ok"}]}))
        return subprocess.CompletedProcess(argv, 0, stdout='{"type":"turn.completed","usage":{"input_tokens":10,"output_tokens":20}}\n', stderr="")

    adapter = CodexCLIAdapter(executable=str(executable), worktree=tmp_path, runner=runner, environment={"PATH": "/usr/bin"})
    result = adapter.invoke({"input": {"prompt": "change file"}, "edit_scope": ["engine/a.py"],
                             "context_refs": [], "reason": "task", "output_schema": {"type": "object"}},
                            model="gpt-6-luna", timeout_seconds=30, max_output_tokens=100,
                            idempotency_key="run-1", cancellation_token="cancel")
    argv = seen["argv"]
    assert argv[1:4] == ["exec", "--ephemeral", "-c"]
    assert argv[argv.index("-c") + 1] == "cli_auth_credentials_store=file"
    assert argv[argv.index("-c", argv.index("-c") + 1) + 1] == "features.network_proxy=false"
    assert "--ignore-user-config" in argv
    assert argv[argv.index("--sandbox") + 1] == "read-only"
    assert argv[argv.index("--cd") + 1] == str(tmp_path.resolve())
    assert "--dangerously-bypass-approvals-and-sandbox" not in argv
    assert "cli_auth_credentials_store=file" in argv
    assert seen["output"].parent.is_relative_to(tmp_path.resolve())
    assert seen["output"].parent == _artifact_directory(tmp_path.resolve(), "run-1")
    assert seen["schema_mode"] == 0o600
    assert not seen["output"].exists()
    assert seen["kwargs"]["timeout"] == 30 and seen["kwargs"]["cwd"] == tmp_path.resolve()
    assert result["output"]["files"][0]["path"] == "engine/a.py"
    assert result["usage"]["input_tokens"] == 10 and result["usage"]["output_tokens"] == 20
    assert result["transport"] == "cli"


def test_cli_artifact_directory_is_execution_bound_exclusive_and_cleaned(tmp_path):
    expected = _artifact_directory(tmp_path, "SELF-PROVIDER-CLI-20261211-01:1")
    assert expected == _artifact_directory(tmp_path, "SELF-PROVIDER-CLI-20261211-01:1")
    with _private_artifact_directory(tmp_path, "SELF-PROVIDER-CLI-20261211-01:1") as actual:
        assert actual == expected
        assert stat.S_IMODE(actual.stat().st_mode) == 0o700
        with pytest.raises(CLIExecutionError, match="artifact_scope_collision"):
            with _private_artifact_directory(tmp_path, "SELF-PROVIDER-CLI-20261211-01:1"):
                pytest.fail("colliding invocation scope was reused")
    assert not expected.exists()


def test_subscription_default_model_omits_unverified_model_argument(tmp_path):
    executable = tmp_path / "codex"
    executable.write_text("#!/bin/sh\nexit 0\n")
    executable.chmod(0o755)
    seen = {}

    def runner(argv, **kwargs):
        seen["argv"] = argv
        output = Path(argv[argv.index("--output-last-message") + 1])
        output.write_text(json.dumps({"files": []}))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    adapter = CodexCLIAdapter(executable=str(executable), worktree=tmp_path, runner=runner,
                              environment={"PATH": "/usr/bin"})
    adapter.invoke({"input": {"prompt": "probe"}, "edit_scope": ["probe.txt"],
                    "output_schema": {"type": "object"}}, model="subscription-default",
                   timeout_seconds=60, max_output_tokens=256,
                   idempotency_key="probe", cancellation_token="cancel")
    argv = seen["argv"]
    assert "--model" not in argv
    assert "--sandbox" in argv and argv[argv.index("--sandbox") + 1] == "read-only"
    assert argv[argv.index("-c") + 1] == "cli_auth_credentials_store=file"
    assert "features.network_proxy=false" in argv


def test_cli_output_reader_rejects_symlinks_and_sets_exact_private_mode(tmp_path):
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    output = candidate / "output.json"
    output.write_text('{"ok":true}')
    output.chmod(0o644)

    assert _read_private_json(output, candidate) == {"ok": True}
    assert stat.S_IMODE(output.stat().st_mode) == 0o600

    outside = tmp_path / "outside.json"
    outside.write_text('{"outside":true}')
    link = candidate / "link.json"
    link.symlink_to(outside)
    with pytest.raises(CLIExecutionError, match="scope_invalid"):
        _read_private_json(link, candidate)


def test_codex_cli_rejects_scope_escape_before_launch(tmp_path):
    executable = tmp_path / "codex"
    executable.write_text("#!/bin/sh\nexit 0\n")
    executable.chmod(0o755)
    calls = []
    adapter = CodexCLIAdapter(executable=str(executable), worktree=tmp_path,
                              runner=lambda *args, **kwargs: calls.append(args))
    with pytest.raises(ValueError, match="edit_scope_invalid"):
        adapter.invoke({"input": {"prompt": "x"}, "edit_scope": ["../secret"], "output_schema": {"type": "object"}},
                       model="m", timeout_seconds=1, max_output_tokens=1,
                       idempotency_key="id", cancellation_token="token")
    assert calls == []


def test_codex_cli_timeout_is_ambiguous_and_usage_unknown_stays_null(tmp_path):
    executable = tmp_path / "codex"
    executable.write_text("#!/bin/sh\nexit 0\n")
    executable.chmod(0o755)
    def timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired("codex", 1)
    adapter = CodexCLIAdapter(executable=str(executable), worktree=tmp_path, runner=timeout)
    with pytest.raises(TimeoutError, match="outcome_unknown"):
        adapter.invoke({"input": {"prompt": "x"}, "edit_scope": ["a.py"],
                        "output_schema": {"type": "object"}}, model="m", timeout_seconds=1,
                       max_output_tokens=1, idempotency_key="id", cancellation_token="token")
    assert adapter._usage("{\"type\":\"turn.completed\"}") == {
        "input_tokens": None, "output_tokens": None, "cached_tokens": None, "reasoning_tokens": None}


def test_codex_cli_routes_production_call_through_process_policy_and_cancellation(tmp_path, monkeypatch):
    from engine.process import ProcessPolicy, ProcessResult
    executable = tmp_path / "codex"
    executable.write_text("#!/bin/sh\nexit 0\n")
    executable.chmod(0o755)
    seen = {}
    policy = ProcessPolicy(tmp_path, (tmp_path,), {str(executable): [[]]}, frozenset(),
                           lambda _context: None)
    def process_runner(request, *, policy, cancel_check):
        seen.update(request=request, policy=policy, cancelled=cancel_check())
        return ProcessResult("cancelled", "cancelled", -15, "", False)
    monkeypatch.setattr("providers.codex_cli.run_process", process_runner)
    adapter = CodexCLIAdapter(executable=str(executable), worktree=tmp_path,
        cancellation_check=lambda _token: True,
        process_policy_factory=lambda _argv, _cwd, _outputs: policy)
    with pytest.raises(CLIExecutionError, match="cancelled_outcome_unknown"):
        adapter.invoke({"input": {"prompt": "x"}, "edit_scope": ["a.py"],
                        "output_schema": {"type": "object"}}, model="m", timeout_seconds=2,
                       max_output_tokens=1, idempotency_key="id", cancellation_token="cancel")
    assert seen["cancelled"] is True
    assert seen["request"]["stdin_text"]
    assert seen["request"]["argv"][0] == str(executable.resolve())



def test_native_cli_cannot_launch_without_process_policy(tmp_path,monkeypatch):
    from providers.codex_cli import CLIUnavailable
    executable=tmp_path/'codex';executable.write_text('#!/bin/sh\nexit 0\n');executable.chmod(0o755)
    monkeypatch.setenv('OPENAI_API_KEY','synthetic-test-only')
    monkeypatch.setattr('providers.codex_cli.run_process',lambda *a,**k:pytest.fail('process launched without policy'))
    adapter=CodexCLIAdapter(executable=str(executable),worktree=tmp_path)
    assert 'OPENAI_API_KEY' not in adapter._environment
    with pytest.raises(CLIUnavailable,match='cli_process_policy_unavailable'):
        adapter.invoke({'input':{'prompt':'x'},'edit_scope':['a.py'],'output_schema':{'type':'object'}},model='m',timeout_seconds=1,max_output_tokens=1,idempotency_key='id',cancellation_token='cancel')


def test_governed_argv_uses_shell_registration_gate_and_subscription_auth(tmp_path):
    from providers.codex_cli import build_exec_argv, cli_restriction_args, CLI_DISABLED_FEATURES
    candidate = tmp_path.resolve()
    argv = build_exec_argv("/verified/codex", candidate, "subscription-default", "probe:1")
    assert argv[0:3] == ["/verified/codex", "exec", "--ephemeral"]
    assert argv[7:7 + len(cli_restriction_args())] == cli_restriction_args()
    assert 'forced_login_method="chatgpt"' in argv
    assert 'approval_policy="never"' in argv
    assert 'web_search="disabled"' in argv
    assert 'mcp_servers={}' in argv
    disabled = {argv[i+1] for i, value in enumerate(argv) if value == "--disable"}
    assert disabled == set(CLI_DISABLED_FEATURES)
    assert {"shell_tool", "apps", "hooks", "multi_agent", "multi_agent_v2", "plugins", "code_mode", "js_repl"} <= disabled
    assert "unified_exec" not in disabled
    assert "--model" not in argv
    assert argv[argv.index("--sandbox")+1] == "read-only"
    assert argv[argv.index("--output-last-message")+1] == str(_artifact_directory(candidate, "probe:1") / "last-message.json")
    assert not _artifact_directory(candidate, "probe:1").exists()

# MIN-01: test-first native Codex usage event contract (operator-authored).
def test_min01_native_usage_components():
    native = {"type": "turn.completed", "usage": {
        "input_tokens": 10908, "cached_input_tokens": 4096,
        "cache_write_input_tokens": 128, "output_tokens": 73,
        "reasoning_output_tokens": 32}}
    assert CodexCLIAdapter._usage(json.dumps(native)) == {
        "input_tokens": 10908, "cached_tokens": 4096,
        "output_tokens": 73, "reasoning_tokens": 32}


def test_min01_native_zero_precedes_legacy_alias():
    usage = {"cached_input_tokens": 0, "cached_tokens": 12,
             "reasoning_output_tokens": 0, "reasoning_tokens": 3}
    assert CodexCLIAdapter._usage(json.dumps({"usage": usage})) == {
        "input_tokens": None, "output_tokens": None,
        "cached_tokens": 0, "reasoning_tokens": 0}


def test_min01_invalid_native_values_remain_unknown():
    for invalid in (True, -1, 1.5, "5", None):
        usage = {"cached_input_tokens": invalid, "cached_tokens": 10,
                 "reasoning_output_tokens": invalid, "reasoning_tokens": 10}
        assert CodexCLIAdapter._usage(json.dumps({"usage": usage})) == {
            "input_tokens": None, "output_tokens": None,
            "cached_tokens": None, "reasoning_tokens": None}
    assert CodexCLIAdapter._usage('{"type":"turn.completed","usage":{}}') == {
        "input_tokens": None, "output_tokens": None,
        "cached_tokens": None, "reasoning_tokens": None}


def test_min01_legacy_nested_usage_and_event_compatibility():
    lines = ["not json", json.dumps({"response": {"usage": {
        "input_tokens": 7, "output_tokens": 2, "cached_tokens": 4,
        "reasoning_tokens": 1}}}), json.dumps({"usage": {"output_tokens": 3}})]
    assert CodexCLIAdapter._usage("\n".join(lines)) == {
        "input_tokens": 7, "output_tokens": 3,
        "cached_tokens": 4, "reasoning_tokens": 1}


@pytest.mark.parametrize('status,reason,output,truncated,expected', [
    ('denied', 'policy_denied', '', False, 'cli_process_policy_denied'),
    ('denied', 'permission_revoked', '', False, 'cli_process_permission_revoked'),
    ('timed_out', 'timeout', '', False, 'cli_execution_outcome_unknown'),
    ('timed_out', 'timeout', '{"type":"error","message":"private synthetic text"}', False, 'cli_timeout_after_provider_error_event'),
    ('timed_out', 'timeout', '{"type":"turn.failed","error":{"message":"private synthetic text"}}', False, 'cli_timeout_after_provider_turn_failed'),
    ('timed_out', 'timeout', '{"type":"error","message":"private synthetic text"}', True, 'cli_execution_outcome_unknown'),
    ('failed', 'stdin_delivery_failed', '', False, 'cli_process_stdin_delivery_failed'),
    ('failed', 'process_failed', '{"type":"turn.failed","error":{"message":"private synthetic text"}}', False, 'cli_provider_turn_failed'),
    ('failed', 'process_failed', '{"type":"error","message":"private synthetic text"}', False, 'cli_provider_error_event'),
    ('failed', 'process_failed', '{"type":"item.completed","item":{"text":"private synthetic text"}}', False, 'cli_process_process_failed'),
    ('succeeded', 'allowed', '', True, 'cli_process_output_truncated'),
    ('succeeded', 'allowed', '', False, 'cli_structured_output_unavailable'),
])
def test_native_cli_failure_codes_are_sanitised_and_artifacts_cleaned(tmp_path, monkeypatch, status, reason, output, truncated, expected):
    from engine.process import ProcessPolicy, ProcessResult
    from providers.codex_cli import safe_cli_failure_code
    executable = tmp_path / 'codex'
    executable.write_text('#!/bin/sh\nexit 99\n')
    executable.chmod(0o700)
    policy = ProcessPolicy(tmp_path, (tmp_path,), {str(executable): [[]]}, frozenset(), lambda _: None)
    monkeypatch.setattr('providers.codex_cli.run_process', lambda *a, **k: ProcessResult(
        status, reason, 0 if status == 'succeeded' else 1, output, truncated))
    adapter = CodexCLIAdapter(executable=str(executable), worktree=tmp_path,
        process_policy_factory=lambda *_: policy)
    with pytest.raises((CLIExecutionError, TimeoutError)) as exc:
        adapter.invoke({'input': {'prompt': 'synthetic private prompt'}, 'edit_scope': ['a.py'],
                        'output_schema': {'type': 'object'}}, model='subscription-default',
                       timeout_seconds=10, max_output_tokens=10, idempotency_key='fixture', cancellation_token='cancel')
    assert safe_cli_failure_code(exc.value) == expected
    assert 'private' not in str(exc.value)
    assert not _artifact_directory(tmp_path.resolve(), 'fixture').exists()


def test_adapter_blocks_combined_schema_and_prompt_before_writing_artifacts(tmp_path):
    from providers.codex_cli import CLIUnavailable
    executable=tmp_path/"codex"
    executable.write_text("#!/bin/sh\nexit 99\n")
    executable.chmod(0o700)
    payload={"input":{"prompt":"scheduling"},"edit_scope":["new.py"],"context_refs":[],"reason":"fixture",
             "output_schema":{"type":"object","description":"Σ"*200}}
    total=CodexCLIAdapter.local_prompt_bytes(payload)+len(json.dumps(payload["output_schema"],separators=(",",":")).encode())
    adapter=CodexCLIAdapter(executable=str(executable),worktree=tmp_path,max_context_bytes=total-1,
                            runner=lambda *_a,**_kw:pytest.fail("should never launch"))
    with pytest.raises(CLIUnavailable,match="cli_local_context_limit_exceeded"):
        adapter.invoke(payload,model="subscription-default",timeout_seconds=30,max_output_tokens=100,
                       idempotency_key="bounded",cancellation_token="cancel")
    assert not _artifact_directory(tmp_path,"bounded").exists()

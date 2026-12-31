import hashlib
import json
import os
from pathlib import Path
import subprocess

import pytest

from engine import evidence
from engine.permissions import PermissionDecision
from engine.process import ProcessPolicy, ProcessResult
from tools.testing import run as testing_run

pytestmark = pytest.mark.integration


def _git_repo(path):
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True, capture_output=True)


def _fingerprint(path):
    return evidence.source_fingerprint(path)


def test_nonignored_untracked_file_edit_changes_fingerprint(tmp_path):
    _git_repo(tmp_path)
    source = tmp_path / "tracked.py"
    source.write_text("value = 1\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "tracked.py"], check=True)
    untracked = tmp_path / "new.py"
    untracked.write_text("value = 2\n")

    before = _fingerprint(tmp_path)
    untracked.write_text("value = 3\n")
    after = _fingerprint(tmp_path)

    assert before["digest"] != after["digest"]
    assert "new.py" in after["files"]


def test_deleted_tracked_path_changes_fingerprint_and_is_recorded(tmp_path):
    _git_repo(tmp_path)
    source = tmp_path / "tracked.py"
    source.write_text("value = 1\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "tracked.py"], check=True)

    before = _fingerprint(tmp_path)
    source.unlink()
    after = _fingerprint(tmp_path)

    assert before["digest"] != after["digest"]
    assert {entry["kind"] for entry in after["entries"] if entry["path"] == "tracked.py"} == {"deleted"}


def test_enumeration_order_does_not_change_fingerprint(tmp_path):
    _git_repo(tmp_path)
    (tmp_path / "a.py").write_text("a = 1\n")
    (tmp_path / "b.py").write_text("b = 2\n")

    forward = evidence.source_fingerprint(tmp_path, paths=["a.py", "b.py"])
    reverse = evidence.source_fingerprint(tmp_path, paths=["b.py", "a.py"])

    assert forward["digest"] == reverse["digest"]
    assert forward["entries"] == reverse["entries"]


def test_evidence_output_write_does_not_change_fingerprint(tmp_path):
    _git_repo(tmp_path)
    source = tmp_path / "source.py"
    source.write_text("source = True\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "source.py"], check=True)

    before = _fingerprint(tmp_path)
    output = tmp_path / "builds" / "RIG-TEST" / "evidence" / "result.json"
    output.parent.mkdir(parents=True)
    output.write_text('{"passed":true}\n')
    after = _fingerprint(tmp_path)

    assert before["digest"] == after["digest"]
    assert all("evidence" not in entry["path"].split("/") for entry in after["entries"])


def test_registered_evidence_tool_source_is_not_an_evidence_output(tmp_path):
    _git_repo(tmp_path)
    manifest = tmp_path / "tools/evidence/manifests/register.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text('{"id":"evidence.register"}')
    before = _fingerprint(tmp_path)
    relative = manifest.relative_to(tmp_path).as_posix()
    assert relative in before["files"]
    manifest.write_text('{"id":"evidence.register","version":"2.0.0"}')
    changed = _fingerprint(tmp_path)
    assert changed["digest"] != before["digest"]
    # Keep real result outputs and secrets excluded, including within the
    # registered namespace. Explicit permission-scoped paths agree with Git.
    for name in ("rig-build/builds/RIG-TEST/evidence/result.json",
                 "tools/evidence/evidence/result.json",
                 "tools/evidence/secrets/auth.token"):
        output = tmp_path / name
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text("generated or secret content")
    assert _fingerprint(tmp_path) == changed
    assert evidence.source_fingerprint(tmp_path, paths=[
        relative, "rig-build/builds/RIG-TEST/evidence/result.json",
        "tools/evidence/evidence/result.json", "tools/evidence/secrets/auth.token",
    ], semantic_backlog=True) == changed


def test_runtime_and_secret_outputs_are_excluded(tmp_path):
    _git_repo(tmp_path)
    source = tmp_path / "source.py"
    source.write_text("source = True\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "source.py"], check=True)

    before = _fingerprint(tmp_path)
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime" / "state.db").write_bytes(b"runtime")
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "api.token").write_text("secret")
    (tmp_path / ".env").write_text("TOKEN=secret\n")
    after = _fingerprint(tmp_path)

    assert before["digest"] == after["digest"]


def test_fingerprint_excludes_os_metadata_and_preserves_backlog_semantics(tmp_path):
    _git_repo(tmp_path)
    backlog = tmp_path / "rig-build/backlog.json"
    backlog.parent.mkdir(parents=True)
    backlog.write_text(json.dumps({"items": [{"id": "RIG-1000.1", "title": "Original", "status": "proposed"}]}))

    before = evidence.source_fingerprint(tmp_path)
    (tmp_path / ".DS_Store").write_bytes(b"finder metadata")
    lifecycle = json.loads(backlog.read_text())
    lifecycle["items"][0]["status"] = "verified"
    lifecycle["items"][0]["evidence_ref"] = "rig-build/builds/RIG-1000/evidence/result.json"
    backlog.write_text(json.dumps(lifecycle))
    after_lifecycle = evidence.source_fingerprint(tmp_path)

    assert before["digest"] == after_lifecycle["digest"]
    assert ".DS_Store" not in after_lifecycle["files"]
    assert ".DS_Store" not in {entry["path"] for entry in after_lifecycle["entries"]}

    lifecycle["items"][0]["title"] = "Semantically changed"
    backlog.write_text(json.dumps(lifecycle))
    after_semantic_edit = evidence.source_fingerprint(tmp_path)
    assert after_semantic_edit["digest"] != after_lifecycle["digest"]


def test_external_symlink_target_is_never_opened_or_hashed(tmp_path, monkeypatch):
    _git_repo(tmp_path)
    external = tmp_path.parent / f"{tmp_path.name}-outside.txt"
    external.write_text("private external content\n")
    link = tmp_path / "external-link"
    try:
        link.symlink_to(external)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is unavailable")
    original_open = os.open
    opened = []

    def guarded_open(path, flags, *args, **kwargs):
        candidate = os.fspath(path)
        if isinstance(candidate, (str, bytes)) and os.path.abspath(candidate) == os.path.abspath(external):
            opened.append(candidate)
            raise AssertionError("external symlink target was opened")
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(evidence.os, "open", guarded_open)
    result = _fingerprint(tmp_path)

    link_entry = next(entry for entry in result["entries"] if entry["path"] == "external-link")
    assert link_entry["kind"] == "symlink"
    assert link_entry["target_sha256"] == hashlib.sha256(os.fsencode(str(external))).hexdigest()
    assert hashlib.sha256(external.read_bytes()).hexdigest() not in result["files"].values()
    assert opened == []


def _test_run_evidence(fingerprint):
    source = {"digest": fingerprint["digest"], "files": fingerprint["files"]}
    return {
        "schema_version": "1.0.0",
        "verification_status": "verified_current_source",
        "task_id": "RIG-0001.10",
        "actor": "Codex agent",
        "command": ["./.venv/bin/pytest", "-q", "tests/test_evidence.py"],
        "interpreter": "./.venv/bin/python 3.15.2",
        "dependency_config_fingerprint": "a" * 64,
        "source_fingerprint": {
            "digest": source["digest"],
            "files": source["files"],
            "before": source,
            "after": source,
            "tested": source,
        },
        "started_at": "2026-12-08T10:00:00Z",
        "finished_at": "2026-12-08T10:01:00Z",
        "result": {
            "exit_code": 0,
            "total_count": 5,
            "passed_count": 5,
            "failed_count": 0,
            "blocked_count": 0,
            "skipped_count": 0,
            "outcome": "passed",
        },
        "junit_xml": {"path": "evidence/test-results.xml", "sha256": "b" * 64},
        "environment": {
            "python": "3.15.2",
            "platform": "test platform",
            "working_directory": "/workspace",
        },
    }


def test_current_passing_test_evidence_is_eligible(tmp_path):
    _git_repo(tmp_path)
    source = tmp_path / "test_sample.py"
    source.write_text("assert True\n")
    fingerprint = evidence.source_fingerprint(tmp_path)

    result = evidence.validate_test_evidence(_test_run_evidence(fingerprint), fingerprint)

    assert result == {"status": "eligible", "reason_code": "current_passing_evidence"}


def test_changed_test_source_makes_evidence_stale(tmp_path):
    _git_repo(tmp_path)
    source = tmp_path / "test_sample.py"
    source.write_text("assert True\n")
    tested = evidence.source_fingerprint(tmp_path)
    run = _test_run_evidence(tested)
    source.write_text("assert False\n")
    current = evidence.source_fingerprint(tmp_path)

    result = evidence.validate_test_evidence(run, current)

    assert result == {"status": "stale", "reason_code": "source_fingerprint_changed"}


def test_source_change_during_run_is_invalid(tmp_path):
    _git_repo(tmp_path)
    source = tmp_path / "test_sample.py"
    source.write_text("assert True\n")
    before = evidence.source_fingerprint(tmp_path)
    source.write_text("assert False\n")
    after = evidence.source_fingerprint(tmp_path)
    run = _test_run_evidence(after)
    run["source_fingerprint"]["before"] = {
        "digest": before["digest"], "files": before["files"]
    }

    result = evidence.validate_test_evidence(run, after)

    assert result == {"status": "invalid", "reason_code": "source_changed_during_run"}


def test_blocked_test_counts_are_preserved_and_never_eligible(tmp_path):
    _git_repo(tmp_path)
    (tmp_path / "test_sample.py").write_text("assert True\n")
    fingerprint = evidence.source_fingerprint(tmp_path)
    run = _test_run_evidence(fingerprint)
    run["result"].update({"exit_code": 1, "total_count": 5, "passed_count": 3, "blocked_count": 2, "outcome": "blocked"})

    result = evidence.validate_test_evidence(run, fingerprint)

    assert result == {"status": "blocked", "reason_code": "test_run_blocked"}


def test_missing_actor_is_invalid(tmp_path):
    _git_repo(tmp_path)
    (tmp_path / "test_sample.py").write_text("assert True\n")
    fingerprint = evidence.source_fingerprint(tmp_path)
    run = _test_run_evidence(fingerprint)
    del run["actor"]

    result = evidence.validate_test_evidence(run, fingerprint)

    assert result["status"] == "invalid"
    assert result["reason_code"] == "evidence_schema_invalid"


def test_inconsistent_test_counts_are_invalid(tmp_path):
    _git_repo(tmp_path)
    (tmp_path / "test_sample.py").write_text("assert True\n")
    fingerprint = evidence.source_fingerprint(tmp_path)
    run = _test_run_evidence(fingerprint)
    run["result"]["total_count"] = 6

    result = evidence.validate_test_evidence(run, fingerprint)

    assert result == {"status": "invalid", "reason_code": "test_result_counts_inconsistent"}


def test_failed_test_result_is_preserved(tmp_path):
    _git_repo(tmp_path)
    (tmp_path / "test_sample.py").write_text("assert True\n")
    fingerprint = evidence.source_fingerprint(tmp_path)
    run = _test_run_evidence(fingerprint)
    run["result"].update({"exit_code": 1, "passed_count": 4, "failed_count": 1, "outcome": "failed"})

    result = evidence.validate_test_evidence(run, fingerprint)

    assert result == {"status": "failed", "reason_code": "test_run_failed"}


def test_historical_blocked_and_failed_attempts_remain_in_evidence(tmp_path):
    _git_repo(tmp_path)
    (tmp_path / "test_sample.py").write_text("assert True\n")
    fingerprint = evidence.source_fingerprint(tmp_path)
    run = _test_run_evidence(fingerprint)
    run["execution_history"] = [
        {
            "timestamp": "2026-12-08T10:01:00Z",
            "command": ["./.venv/bin/pytest", "-q"],
            "outcome": "failed",
            "exit_code": 1,
            "test_counts": {"total": 250, "passed": 246, "pytest_failures": 4, "environment_blocked": 2},
            "junit_xml": {"path": "evidence/failed.xml", "sha256": "c" * 64},
            "note": "Two test failures were stale dependency evidence and two required loopback socket access.",
        },
        {
            "timestamp": "2026-12-08T10:02:00Z",
            "command": ["./.venv/bin/pytest", "-q"],
            "outcome": "blocked",
            "exit_code": 1,
            "test_counts": {"total": 250, "passed": 248, "pytest_failures": 2, "environment_blocked": 2},
            "junit_xml": {"path": "evidence/blocked.xml", "sha256": "d" * 64},
            "note": "The remaining two dashboard integration cases required loopback socket access.",
        },
    ]

    result = evidence.validate_test_evidence(run, fingerprint)

    assert result["status"] == "eligible"
    assert [attempt["outcome"] for attempt in run["execution_history"]] == ["failed", "blocked"]


def _capture_policy(root, interpreter, test_paths, junit_path, permission=None):
    exact = [str(interpreter), "-m", "pytest", "-q", *test_paths, f"--junitxml={junit_path}"]
    return ProcessPolicy(
        workspace_root=root,
        allowed_cwd_roots=(root,),
        executable_argv_allowlist={str(interpreter.resolve()): [exact[1:]]},
        allowed_environment_keys=frozenset(),
        permission_check=permission or (lambda context: PermissionDecision(True, "allowed")),
    )


def _fake_capture_run(monkeypatch, *, exit_code=0, xml=True, alter_source=None, xml_text=None):
    def fake(request, *, policy, cancel_event=None):
        if xml:
            output_arg = next(value for value in request["argv"] if value.startswith("--junitxml="))
            target = Path(request["cwd"]) / output_arg.split("=", 1)[1]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(xml_text if xml_text is not None else (
                '<testsuites><testsuite tests="2" failures="1" errors="0" skipped="0">'
                '<testcase classname="tests.test_example" name="test_one"/>'
                '<testcase classname="tests.test_example" name="test_two"><failure/></testcase>'
                '</testsuite></testsuites>'
                if exit_code else
                '<testsuites><testsuite tests="2" failures="0" errors="0" skipped="0">'
                '<testcase classname="tests.test_example" name="test_one"/>'
                '<testcase classname="tests.test_example" name="test_two"/>'
                '</testsuite></testsuites>'
            ))
        if alter_source is not None:
            alter_source.write_text("changed during pytest\n")
        return ProcessResult("succeeded" if exit_code == 0 else "failed", "allowed", exit_code, "captured", False)
    monkeypatch.setattr(evidence, "run_process", fake)


def _capture(tmp_path, *, actor="Codex agent", test_paths=("tests/test_evidence.py",), xml_path="rig-build/builds/RIG-TEST/evidence/results.xml"):
    root = tmp_path.resolve()
    _git_repo(root)
    test_dir = root / "tests"
    test_dir.mkdir(exist_ok=True)
    test_file = root / test_paths[0]
    test_file.parent.mkdir(parents=True, exist_ok=True)
    test_file.write_text("def test_example():\n    assert True\n")
    interpreter = Path(os.sys.executable)
    policy = _capture_policy(root, interpreter, list(test_paths), xml_path)
    return evidence.capture_pytest_evidence(
        root, task_id="RIG-0007.2", test_paths=test_paths, interpreter=interpreter,
        process_policy=policy, junit_xml_path=xml_path,
        dependency_config_fingerprint="a" * 64, actor=actor,
    )


def test_actual_pytest_capture_uses_fixed_authorized_argv_and_records_result(tmp_path, monkeypatch):
    _fake_capture_run(monkeypatch)

    result = _capture(tmp_path)

    assert result["status"] == "passed"
    assert result["evidence"]["result"]["exit_code"] == 0
    assert result["evidence"]["result"]["passed_count"] == 2
    assert result["command"][1:4] == ["-m", "pytest", "-q"]


def test_evidence_write_denial_blocks_before_directory_or_process_side_effect(tmp_path, monkeypatch):
    _fake_capture_run(monkeypatch)
    root = tmp_path.resolve()
    _git_repo(root)
    (root / "tests").mkdir()
    (root / "tests/test_smoke.py").write_text("def test_smoke():\n    assert True\n")
    interpreter = Path(os.sys.executable)
    targets = ["tests/test_smoke.py"]
    junit_path = "rig-build/builds/RIG-TEST/evidence/denied-results.xml"
    output_dir = root / "rig-build/builds/RIG-TEST/evidence"
    result = evidence.capture_pytest_evidence(
        root, task_id="RIG-0007.2", test_paths=targets, interpreter=interpreter,
        process_policy=_capture_policy(root, interpreter, targets, junit_path),
        junit_xml_path=junit_path, dependency_config_fingerprint="a" * 64,
        evidence_write_check=lambda _path: PermissionDecision(False, "grant_missing"),
    )

    assert result["status"] == "blocked"
    assert result["reason_code"] == "evidence_write_denied"
    assert not output_dir.exists()


def test_pytest_capture_uses_authorized_source_path_provider_for_both_fingerprints(tmp_path, monkeypatch):
    _fake_capture_run(monkeypatch)
    root = tmp_path.resolve()
    _git_repo(root)
    (root / "tests").mkdir()
    (root / "tests/test_smoke.py").write_text("def test_smoke():\n    assert True\n")
    interpreter = Path(os.sys.executable)
    targets = ["tests/test_smoke.py"]
    junit_path = "rig-build/builds/RIG-TEST/evidence/provider-results.xml"
    calls = []

    def source_paths_provider():
        calls.append(True)
        return targets

    result = evidence.capture_pytest_evidence(
        root, task_id="RIG-0007.2", test_paths=targets, interpreter=interpreter,
        process_policy=_capture_policy(root, interpreter, targets, junit_path),
        junit_xml_path=junit_path, dependency_config_fingerprint="a" * 64,
        source_paths_provider=source_paths_provider,
    )

    assert result["status"] == "passed"
    assert calls == [True, True]
    assert result["evidence"]["source_fingerprint"]["files"] == {
        "tests/test_smoke.py": __import__("hashlib").sha256((root / targets[0]).read_bytes()).hexdigest()
    }


@pytest.mark.parametrize(
    ("capture_status", "reason", "expected"),
    [("failed", "test_run_failed", "failed"), ("blocked", "test_run_blocked", "blocked_environment")],
)
def test_testing_tool_preserves_failed_and_blocked_execution_outcomes(monkeypatch, tmp_path, capture_status, reason, expected):
    # The capture is mocked, but interpreter preflight still uses a real fixture path.
    (tmp_path / ".venv/bin").mkdir(parents=True)
    (tmp_path / ".venv/bin/python").symlink_to(Path(os.sys.executable).resolve())
    (tmp_path / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    monkeypatch.setattr(testing_run, "_task_targets", lambda *_: ["tests/test_evidence.py"])
    monkeypatch.setattr(testing_run, "capture_pytest_evidence", lambda *args, **kwargs: {
        "status": capture_status, "reason_code": reason,
        "evidence": {"result": {"exit_code": 1, "total_count": 2, "passed_count": 1, "failed_count": 1, "blocked_count": 0, "skipped_count": 0},
                     "junit_xml": {"path": "rig-build/builds/RIG-0007/evidence/run.xml", "sha256": "a" * 64},
                     "source_fingerprint": {"digest": "b" * 64}},
    })
    result = testing_run.run({
        "workspace_id": "rig-build", "workspace_root": str(tmp_path),
        "task_id": "RIG-0007.11", "test_targets": ["tests/test_evidence.py"],
    }, {"_trusted_permission_check": lambda *_: PermissionDecision(True, "allowed")})

    assert result["status"] == expected
    assert result["reason_code"] == reason
    assert result["evidence"]["failed_count"] == 1
    assert result["trace"]["ai_invocations"] == 0


def test_authorized_fixed_pytest_argv_runs_through_process_policy(tmp_path):
    root = tmp_path.resolve()
    _git_repo(root)
    (root / "tests").mkdir()
    (root / "tests" / "test_smoke.py").write_text("def test_smoke():\n    assert True\n")
    interpreter = Path(os.sys.executable)
    test_paths = ["tests/test_smoke.py"]
    junit_path = "rig-build/builds/RIG-TEST/evidence/real-results.xml"
    result = evidence.capture_pytest_evidence(
        root, task_id="RIG-0007.2", test_paths=test_paths, interpreter=interpreter,
        process_policy=_capture_policy(root, interpreter, test_paths, junit_path),
        junit_xml_path=junit_path, dependency_config_fingerprint="a" * 64,
    )

    assert result["status"] == "passed"
    assert result["evidence"]["result"]["total_count"] == 1


def test_nonzero_pytest_exit_is_failed(tmp_path, monkeypatch):
    _fake_capture_run(monkeypatch, exit_code=1)

    result = _capture(tmp_path)

    assert result["status"] == "failed"
    assert result["evidence"]["result"]["exit_code"] == 1
    assert result["evidence"]["result"]["failed_count"] == 1


@pytest.mark.parametrize("xml_text", [
    '<testsuite tests="1" failures="0" errors="0" skipped="0"/>',
    '<testsuite tests="1" failures="0" errors="0" skipped="0">'
    '<testcase classname="tests.test_example" name="test_bad"><failure/></testcase></testsuite>',
], ids=["empty-suite","hidden-failure"])
def test_pytest_capture_rejects_inconsistent_or_empty_junit_reports(tmp_path, monkeypatch, xml_text):
    _fake_capture_run(monkeypatch, xml_text=xml_text)

    result = _capture(tmp_path)

    assert result["status"] == "incomplete"
    assert result["reason_code"] == "junit_xml_invalid"
    assert "evidence" not in result


def test_missing_junit_output_is_incomplete(tmp_path, monkeypatch):
    _fake_capture_run(monkeypatch, xml=False)

    result = _capture(tmp_path)

    assert result["status"] == "incomplete"
    assert result["reason_code"] == "junit_xml_missing"


def test_source_change_during_pytest_is_stale(tmp_path, monkeypatch):
    source = tmp_path / "tests" / "test_evidence.py"
    source.parent.mkdir()
    source.write_text("before\n")
    _fake_capture_run(monkeypatch, alter_source=source)

    result = _capture(tmp_path)

    assert result["status"] == "stale"
    assert result["reason_code"] == "source_changed_during_run"


def test_human_test_evidence_requires_reconciliation_and_keeps_actor(tmp_path, monkeypatch):
    _fake_capture_run(monkeypatch)

    captured = _capture(tmp_path, actor="human")
    current = evidence.source_fingerprint(tmp_path)
    reconciled = evidence.reconcile_human_test_evidence(
        captured["evidence"], repo_root=tmp_path, current_source_fingerprint=current,
    )

    assert captured["evidence"]["actor"] == "human"
    assert reconciled == {"status": "eligible", "reason_code": "current_passing_evidence"}


def test_human_evidence_rejects_modified_junit_file(tmp_path, monkeypatch):
    _fake_capture_run(monkeypatch)
    captured = _capture(tmp_path, actor="human")
    xml_path = tmp_path / captured["evidence"]["junit_xml"]["path"]
    xml_path.write_text("tampered")

    result = evidence.reconcile_human_test_evidence(
        captured["evidence"], repo_root=tmp_path, current_source_fingerprint=evidence.source_fingerprint(tmp_path),
    )

    assert result == {"status": "invalid", "reason_code": "junit_xml_hash_mismatch"}


@pytest.mark.parametrize('scenario,expected', [
    ('passed', 'eligible'), ('all_skipped', 'blocked'), ('required_skipped', 'blocked'),
    ('required_missing', 'blocked'), ('unmapped', 'blocked'), ('failed', 'failed'),
    ('duplicate', 'invalid'), ('wrong_task', 'blocked'), ('candidate_policy_changed', 'blocked'),
])
def test_candidate_gate_uses_trusted_mandatory_test_identities(tmp_path, scenario, expected):
    """The trusted catalogue, not candidate policy or test count, decides coverage."""
    from engine.regression import validate_candidate_test_run
    policy = tmp_path / 'trusted'
    candidate = tmp_path / 'candidate'
    _git_repo(candidate)
    task_id = 'RIG-0001.10'
    backlog = {'items': [{'id': task_id, 'test_refs': ['TST-required'],
                         'acceptance_criteria_refs': ['AC-required']}]}
    spec = {'items': [{'id': 'TST-required', 'backlog_ref': task_id,
                       'acceptance_criteria_ref': 'AC-required', 'cases': [
                           {'id': 'case-1', 'pytest_node_id': 'tests.test_example::test_required'}]}]}
    if scenario == 'unmapped':
        del spec['items'][0]['cases'][0]['pytest_node_id']
    for root in (policy, candidate):
        (root / 'rig-build/requirements').mkdir(parents=True)
        (root / 'rig-build/backlog.json').write_text(json.dumps(backlog))
        (root / 'rig-build/requirements/test_specifications.json').write_text(json.dumps(spec))
    if scenario == 'candidate_policy_changed':
        spec['items'][0]['cases'][0]['pytest_node_id'] = 'tests.test_example::test_other'
        (candidate / 'rig-build/requirements/test_specifications.json').write_text(json.dumps(spec))
    xml_path = candidate / 'rig-build/builds/RIG-0001/evidence/result.xml'
    xml_path.parent.mkdir(parents=True)
    source = evidence.source_fingerprint(candidate)
    required = '<testcase classname="tests.test_example" name="test_required"/>'
    other = '<testcase classname="tests.test_example" name="test_other"/>'
    skipped = '<testcase classname="tests.test_example" name="test_required"><skipped/></testcase>'
    failed = '<testcase classname="tests.test_example" name="test_required"><failure/></testcase>'
    cases, failure_count, skip_count = {
        'passed': ([required, other], 0, 0), 'all_skipped': ([skipped], 0, 1),
        'required_skipped': ([skipped, other], 0, 1), 'required_missing': ([other], 0, 0),
        'unmapped': ([required], 0, 0), 'failed': ([failed], 1, 0),
        'duplicate': ([required, required], 0, 0), 'wrong_task': ([required], 0, 0),
        'candidate_policy_changed': ([other], 0, 0),
    }[scenario]
    xml_path.write_text(f'<testsuite tests="{len(cases)}" failures="{failure_count}" errors="0" skipped="{skip_count}">'+''.join(cases)+'</testsuite>')
    record = _test_run_evidence(source)
    record['junit_xml'] = {'path': xml_path.relative_to(candidate).as_posix(),
                           'sha256': hashlib.sha256(xml_path.read_bytes()).hexdigest()}
    record['result'] = {'total_count': len(cases), 'passed_count': len(cases)-failure_count-skip_count,
                        'failed_count': failure_count, 'blocked_count': 0, 'skipped_count': skip_count,
                        'exit_code': int(bool(failure_count)), 'outcome': 'failed' if failure_count else 'passed'}
    if scenario == 'wrong_task':
        record['task_id'] = 'RIG-0001.11'
    result = validate_candidate_test_run(candidate, policy, task_id, record, source=source)
    assert result['status'] == expected, result
    if scenario == 'all_skipped':
        assert evidence.validate_test_evidence(record, source)['reason_code'] == 'no_passing_tests'
    if scenario in {'required_missing', 'candidate_policy_changed'}:
        assert result['reason_code'] == 'mandatory_test_nodes_missing'

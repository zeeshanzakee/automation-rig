"""Trusted, task-scoped deterministic pytest execution binding."""

from __future__ import annotations

import ast
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
from typing import Any, Iterable, Mapping

from engine.backlog import flatten_items, validate_backlog
from engine.candidate_isolation import MacOSCandidateIsolation
from engine.evidence import FingerprintError, capture_pytest_evidence
from engine.permissions import PermissionDecision
from engine.preflight import resolve_interpreter
from engine.process import ProcessPolicy, run_process
from engine.registry import ROOT
from engine.runtime_paths import shared_state_root


_TASK_ID = re.compile(r"^RIG-[0-9]{4}\.[0-9]+$")
_GIT_PATHS_ARGS = ["-c", "core.quotePath=true", "ls-files", "--cached", "--others", "--exclude-standard"]


def _task_targets(root: Path, task_id: str) -> list[str] | None:
    try:
        backlog_path = root / "rig-build" / "backlog.json"
        if backlog_path.is_symlink() or not backlog_path.is_file():
            return None
        backlog = json.loads(backlog_path.read_text())
        if validate_backlog(backlog):
            return None
        task = next((item for item in flatten_items(backlog) if item.get("id") == task_id), None)
        if not isinstance(task, Mapping) or task.get("subtasks"):
            return None
        candidates = set()
        for field in ("files_to_read", "files_to_modify"):
            paths = task.get(field, [])
            if not isinstance(paths, list):
                return None
            for value in paths:
                if not isinstance(value, str) or not value.startswith("tests/") or not value.endswith(".py") or ".." in Path(value).parts:
                    continue
                target = root / value
                current = root
                for part in Path(value).parts:
                    current = current / part
                    if current.is_symlink():
                        return None
                resolved = target.resolve(strict=True)
                if resolved.is_file() and resolved.is_relative_to((root / "tests").resolve(strict=True)):
                    candidates.add(value)
        return sorted(candidates) or None
    except (OSError, RuntimeError, UnicodeError, json.JSONDecodeError, TypeError, ValueError):
        return None


def _decode_git_paths(output: str) -> list[bytes] | None:
    """Decode Git's C-quoted path output without dropping arbitrary bytes."""
    paths: list[bytes] = []
    try:
        for line in output.splitlines():
            value = ast.literal_eval(line) if line.startswith('"') else line
            if not isinstance(value, str) or not value:
                return None
            try:
                paths.append(value.encode("latin-1") if line.startswith('"') else value.encode("utf-8"))
            except UnicodeEncodeError:
                return None
        return paths
    except (SyntaxError, ValueError):
        return None


def _result(status: str, reason: str, evidence: Mapping[str, Any] | None = None) -> dict[str, Any]:
    payload = None
    if isinstance(evidence, Mapping):
        result = evidence.get("result") if isinstance(evidence.get("result"), Mapping) else {}
        junit = evidence.get("junit_xml") if isinstance(evidence.get("junit_xml"), Mapping) else {}
        fingerprints = evidence.get("source_fingerprint") if isinstance(evidence.get("source_fingerprint"), Mapping) else {}
        payload = {
            "exit_code": result.get("exit_code"), "total_count": result.get("total_count"),
            "passed_count": result.get("passed_count"), "failed_count": result.get("failed_count"),
            "blocked_count": result.get("blocked_count"), "skipped_count": result.get("skipped_count"),
            "junit_path": junit.get("path"), "junit_sha256": junit.get("sha256"),
            "source_fingerprint": fingerprints.get("digest"),
        }
    return {
        "status": status,
        "reason_code": reason,
        "evidence": payload,
        # The complete capture is retained by the registered workflow checkpoint.
        "evidence_record": dict(evidence) if isinstance(evidence, Mapping) and evidence.get("schema_version") == "1.0.0" else None,
        "trace": {"agent_id": "testing", "display_name": "Noah", "skill_id": "testing.execute", "ai_invocations": 0},
    }


def run(payload: Mapping[str, Any], context: Mapping[str, Any]) -> dict[str, Any]:
    """Run only task-declared pytest files with explicit, permission-checked argv."""
    from engine.platform_support import native_effects_supported
    if not native_effects_supported():
        return _result("blocked_environment", "platform_native_effects_unavailable")
    permission_check = context.get("_trusted_permission_check")
    if not callable(permission_check):
        return _result("denied", "permission_evaluator_unavailable")
    try:
        if payload.get("workspace_id") != "rig-build" or not isinstance(payload.get("workspace_root"), str):
            return _result("denied", "workspace_scope_invalid")
        task_id = payload.get("task_id")
        if not isinstance(task_id, str) or _TASK_ID.fullmatch(task_id) is None:
            return _result("rejected", "invalid_task_id")
        supplied_root = Path(payload["workspace_root"])
        if supplied_root.is_symlink():
            return _result("denied", "workspace_symlink")
        root = supplied_root.resolve(strict=True)
        if not root.is_dir():
            return _result("denied", "workspace_unavailable")
        interpreter = resolve_interpreter(root)
        if interpreter.source != "workspace_venv" or not interpreter.path.is_relative_to(root):
            return _result("blocked_environment", "approved_workspace_interpreter_unavailable")
        targets = _task_targets(root, task_id)
        requested = payload.get("test_targets")
        if targets is None or not isinstance(requested, list) or sorted(requested) != targets or len(set(requested)) != len(requested):
            return _result("denied", "test_targets_not_approved_for_task")
        encoded_targets = json.dumps(targets, separators=(",", ":"), ensure_ascii=False)
        testing_scope = {
            "resource": "test_execution", "workspace_id": "rig-build",
            "task_id": task_id, "profile": "pytest.task_scoped.v1", "targets": encoded_targets,
        }
        filesystem_scope = {"resource": "filesystem", "workspace_id": "rig-build", "path": str(root)}
        for permission, scope in (("testing.execute", testing_scope), ("filesystem.read", filesystem_scope)):
            try:
                decision = permission_check(permission, scope)
            except Exception:
                decision = None
            if not isinstance(decision, PermissionDecision) or not decision.allowed or decision.reason_code != "allowed":
                return _result("denied", f"{permission.replace('.', '_')}_denied")
        from engine.test_network import scope as network_scope, profile as network_profile
        network = network_scope(task_id, root, targets)
        if network is not None:
            decision = permission_check('network.local', network)
            if not isinstance(decision, PermissionDecision) or not decision.allowed or decision.reason_code != 'allowed':
                return _result('denied', 'test_local_tcp4_bind_denied')
        git_value = shutil.which("git")
        if git_value is None:
            return _result("blocked_environment", "git_unavailable_for_source_fingerprint")
        git_invocation = Path(git_value).absolute()
        git_canonical = git_invocation.resolve(strict=True)
        parent_task = task_id.split(".", 1)[0]
        label = payload.get("evidence_label")
        if label is not None and (not isinstance(label, str) or re.fullmatch(r"[a-f0-9]{24}", label) is None):
            return _result("rejected", "evidence_label_invalid")
        suffix = f"-{label}" if label is not None else ""
        junit_relative = f"rig-build/builds/{parent_task}/evidence/noah-test-run-{task_id}{suffix}.xml"
        record_ref = junit_relative[:-4] + ".json" if label is not None else None
        if record_ref is not None:
            from tools.release.build_manifest import _ensure_output_directory
            record_path = root / record_ref
            if record_path.exists() or record_path.is_symlink():
                return _result("blocked_environment", "candidate_record_already_exists")
            decision = permission_check("evidence.write", {"resource": "test_evidence", "workspace_id": "rig-build", "path": str(record_path)})
            if not isinstance(decision, PermissionDecision) or not decision.allowed or decision.reason_code != "allowed":
                return _result("denied", "test_record_write_denied")
        pytest_args = ["-m", "pytest", "-q", *targets, f"--junitxml={junit_relative}"]
        git_scope_args = list(_GIT_PATHS_ARGS)
        argv_rules = {
            str(interpreter.path): [pytest_args],
            str(git_invocation): [git_scope_args],
        }

        def process_permission(request: Mapping[str, Any]) -> PermissionDecision:
            raw_args = list(request["argv"])
            if request["executable"] == str(interpreter.canonical_path) and raw_args == pytest_args:
                invocation = str(interpreter.path)
            elif request["executable"] == str(git_canonical) and raw_args == git_scope_args:
                invocation = str(git_invocation)
            else:
                return PermissionDecision(False, "explicit_deny")
            scope = {
                "resource": "process", "workspace_id": "rig-build",
                "executable": request["executable"], "invocation": invocation,
                "cwd": request["cwd"], "argv": json.dumps(raw_args, separators=(",", ":"), ensure_ascii=False),
            }
            return permission_check("process.execute", scope)

        policy = ProcessPolicy(
            workspace_root=root,
            allowed_cwd_roots=(root,),
            executable_argv_allowlist=argv_rules,
            allowed_environment_keys=frozenset({"GIT_OPTIONAL_LOCKS"}),
            permission_check=process_permission,
            separate_stderr=True,
        )

        def source_paths_provider() -> Iterable[bytes]:
            request = {
                "argv": [str(git_invocation), *git_scope_args], "cwd": str(root),
                "env": {"GIT_OPTIONAL_LOCKS": "0"}, "timeout_seconds": 15,
                "max_output_bytes": 1_048_576,
            }
            result = run_process(request, policy=policy)
            if result.status != "succeeded" or result.exit_code != 0 or result.output_truncated:
                raise FingerprintError("git_path_enumeration_failed")
            decoded = _decode_git_paths(result.output)
            if decoded is None:
                raise FingerprintError("git_path_output_invalid")
            return decoded

        dependency_fingerprint = hashlib.sha256(
            (root / "pyproject.toml").read_bytes() + b"\0" + task_id.encode() + b"\0" + "\n".join(targets).encode()
        ).hexdigest()
        candidate_policy = replace(policy, separate_stderr=False, candidate_isolation=MacOSCandidateIsolation(
            candidate_root=root,
            stable_root=ROOT,
            protected_roots=(shared_state_root(ROOT),),
            writable_outputs=(root / junit_relative,),
            local_tcp4_bind_ports=network_profile(task_id, targets) or (),
        ))
        result = capture_pytest_evidence(
            root, task_id=task_id, test_paths=targets, interpreter=interpreter.path,
            process_policy=candidate_policy, junit_xml_path=junit_relative,
            dependency_config_fingerprint=dependency_fingerprint, actor="Noah",
            source_paths_provider=source_paths_provider,
            evidence_write_check=lambda path: permission_check(
                "evidence.write", {"resource": "test_evidence", "workspace_id": "rig-build", "path": str(path)}
            ),
        )
        status = result.get("status")
        reason = result.get("reason_code", "unknown")
        evidence = result.get("evidence") if isinstance(result.get("evidence"), Mapping) else None
        if status == "passed":
            answer = _result("passed", str(reason), evidence)
            if record_ref is not None:
                from tools.release.build_manifest import _write_immutable
                decision = permission_check("evidence.write", {"resource": "test_evidence", "workspace_id": "rig-build", "path": str(root / record_ref)})
                if not isinstance(decision, PermissionDecision) or not decision.allowed or decision.reason_code != "allowed":
                    return _result("denied", "test_record_write_denied", evidence)
                path = _ensure_output_directory(root, record_ref)
                if _write_immutable(path, (json.dumps(evidence, sort_keys=True, indent=2) + "\n").encode()) != "manifest_prepared":
                    return _result("blocked_environment", "test_record_write_failed", evidence)
                answer["record_ref"] = record_ref
            return answer
        if status in {"blocked", "incomplete"} or reason in {"source_fingerprint_failed", "source_fingerprint_failed_after_run", "runner_input_invalid"}:
            return _result("blocked_environment", str(reason), evidence)
        if status == "failed":
            return _result("failed", str(reason), evidence)
        if status == "stale":
            return _result("stale", str(reason), evidence)
        return _result("failed", str(reason), evidence)
    except (OSError, RuntimeError, UnicodeError, TypeError, ValueError, FingerprintError):
        return _result("blocked_environment", "test_runner_execution_unavailable")

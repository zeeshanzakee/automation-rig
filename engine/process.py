"""Controlled, policy-checked subprocess execution.

This module does not provide an operating-system sandbox. The caller's OS
controls remain authoritative; this code applies an additional deterministic
allowlist and rechecks policy immediately before process creation.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
import json
import os
from pathlib import Path
import signal
import subprocess
import threading
import time
from typing import Any

from jsonschema import Draft202012Validator

from engine.candidate_isolation import CandidateIsolation
from engine.permissions import PermissionDecision, check_executable_scope, check_filesystem_scope


ROOT = Path(__file__).resolve().parents[1]
PROCESS_REQUEST_SCHEMA = json.loads(
    (ROOT / "contracts" / "process-request.v1.schema.json").read_text()
)
Draft202012Validator.check_schema(PROCESS_REQUEST_SCHEMA)
_REQUEST_VALIDATOR = Draft202012Validator(PROCESS_REQUEST_SCHEMA)
_MAX_TIMEOUT_SECONDS = 3600
_MAX_OUTPUT_BYTES = 1_048_576
_TERMINATE_GRACE_SECONDS = 0.25
# Trusted in-process orchestration scope; never populated from a tool payload.
_execution_stop_check: ContextVar[Callable[[], bool] | None] = ContextVar("execution_stop_check", default=None)


def execution_stop_requested() -> bool:
    check = _execution_stop_check.get()
    return check is not None and _is_cancelled(check)


@dataclass(frozen=True)
class ProcessPolicy:
    workspace_root: Path
    allowed_cwd_roots: Sequence[Path]
    executable_argv_allowlist: Mapping[str, Sequence[Sequence[str]]]
    allowed_environment_keys: frozenset[str]
    permission_check: Callable[[Mapping[str, Any]], PermissionDecision] | None
    candidate_isolation: CandidateIsolation | None = None
    separate_stderr: bool = False


@dataclass(frozen=True)
class ProcessResult:
    status: str
    reason_code: str
    exit_code: int | None
    output: str
    output_truncated: bool
    stderr: str = ""


def _invalid_result(reason_code: str) -> ProcessResult:
    return ProcessResult(status="denied", reason_code=reason_code, exit_code=None, output="", output_truncated=False)


def _validate_request(request: object) -> bool:
    if not isinstance(request, Mapping):
        return False
    if list(_REQUEST_VALIDATOR.iter_errors(request)):
        return False
    argv = request["argv"]
    if any("\x00" in value for value in argv):
        return False
    if "stdin_text" in request and not isinstance(request["stdin_text"], str):
        return False
    if isinstance(request.get("stdin_text"), str):
        try:
            if len(request["stdin_text"].encode("utf-8")) > _MAX_OUTPUT_BYTES:
                return False
        except UnicodeEncodeError:
            return False
    if not Path(argv[0]).is_absolute() or not Path(request["cwd"]).is_absolute():
        return False
    return True


def _canonical_executable_rules(
    allowlist: Mapping[str, Sequence[Sequence[str]]],
) -> dict[str, Sequence[Sequence[str]]] | None:
    if not isinstance(allowlist, Mapping) or not allowlist:
        return None
    resolved: dict[str, Sequence[Sequence[str]]] = {}
    try:
        for path_value, rules in allowlist.items():
            path = Path(path_value)
            if not path.is_absolute():
                return None
            canonical = path.resolve(strict=True)
            if str(canonical) in resolved:
                return None
            resolved[str(canonical)] = rules
    except (OSError, RuntimeError, TypeError, ValueError):
        return None
    return resolved


def _check_policy(
    request: Mapping[str, Any],
    policy: ProcessPolicy,
) -> tuple[PermissionDecision | None, Path | None, Path | None, list[str] | None]:
    if not callable(policy.permission_check):
        return None, None, None, None
    try:
        canonical_exec = Path(request["argv"][0]).resolve(strict=True)
        executable_rules = _canonical_executable_rules(policy.executable_argv_allowlist)
        if executable_rules is None:
            return None, None, None, None
        argv_rules = executable_rules.get(str(canonical_exec))
        if argv_rules is None:
            return None, None, None, None
        executable_decision = check_executable_scope(
            canonical_exec,
            request["argv"][1:],
            allowed_executables=[canonical_exec],
            allowed_argv=argv_rules,
        )
        if not executable_decision.allowed:
            return None, None, None, None

        canonical_cwd = None
        for cwd_root in policy.allowed_cwd_roots:
            cwd_decision = check_filesystem_scope(
                request["cwd"],
                workspace_root=policy.workspace_root,
                grant_root=cwd_root,
                operation="filesystem.read",
            )
            if cwd_decision.allowed:
                canonical_cwd = cwd_decision.canonical_path
                break
        if canonical_cwd is None:
            return None, None, None, None

        env = request["env"]
        if any(key not in policy.allowed_environment_keys for key in env):
            return None, None, None, None
        if any(not isinstance(value, str) or "\x00" in value for value in env.values()):
            return None, None, None, None
        permission_context = {
            "permission": "process.execute",
            "executable": str(canonical_exec),
            "argv": list(request["argv"][1:]),
            "cwd": str(canonical_cwd),
        }
        try:
            permission_decision = policy.permission_check(permission_context)
        except Exception:
            return None, None, None, None
        if (
            not isinstance(permission_decision, PermissionDecision)
            or not permission_decision.allowed
            or permission_decision.reason_code != "allowed"
        ):
            return None, None, None, None
        return permission_decision, canonical_exec, canonical_cwd, list(request["argv"])
    except (OSError, RuntimeError, TypeError, ValueError):
        return None, None, None, None


def _terminate_process(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGTERM)
        else:
            process.terminate()
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=_TERMINATE_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        try:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        except ProcessLookupError:
            pass
        process.wait()


def _is_cancelled(check: Callable[[], bool]) -> bool:
    try:
        return check() is True
    except Exception:
        return True


def run_process(
    request: object,
    *,
    policy: ProcessPolicy,
    cancel_event: threading.Event | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> ProcessResult:
    """Validate and run one exact argv under explicit executable, cwd and env grants."""
    from engine.platform_support import native_effects_supported
    if not native_effects_supported():
        return ProcessResult("blocked_environment", "platform_native_effects_unavailable", None, "", False)
    inherited = _execution_stop_check.get()
    if inherited is not None:
        local_check = cancel_check
        cancel_check = lambda: _is_cancelled(inherited) or (local_check is not None and _is_cancelled(local_check))
    if not _validate_request(request):
        return _invalid_result("invalid_request")
    request = {
        "argv": list(request["argv"]),
        "cwd": request["cwd"],
        "env": dict(request["env"]),
        "timeout_seconds": request["timeout_seconds"],
        "max_output_bytes": request["max_output_bytes"],
        **({"stdin_text": request["stdin_text"]} if "stdin_text" in request else {}),
    }
    if not isinstance(policy, ProcessPolicy):
        return _invalid_result("policy_unavailable")
    if cancel_event is not None and not callable(getattr(cancel_event, "is_set", None)):
        return _invalid_result("invalid_request")
    if cancel_check is not None and not callable(cancel_check):
        return _invalid_result("invalid_request")
    if ((cancel_event is not None and cancel_event.is_set())
            or (cancel_check is not None and _is_cancelled(cancel_check))):
        return ProcessResult("cancelled", "cancelled", None, "", False)

    max_output = request["max_output_bytes"]
    output = bytearray()
    stderr_output = bytearray()
    output_lock = threading.Lock()
    truncated = [False]
    input_failed = [False]

    def drain_output(stream, target=output) -> None:
        try:
            while True:
                chunk = stream.read(8192)
                if not chunk:
                    break
                with output_lock:
                    remaining = max_output - len(target)
                    if remaining > 0:
                        target.extend(chunk[:remaining])
                    if len(chunk) > remaining:
                        truncated[0] = True
        finally:
            stream.close()

    def send_input(stream, data: bytes) -> None:
        try:
            stream.write(data)
            stream.flush()
        except (BrokenPipeError, OSError):
            input_failed[0] = True
        finally:
            stream.close()

    # Check executable, cwd, environment and permissions at the operation boundary.
    checked = _check_policy(request, policy)
    if checked[0] is None or checked[1] is None or checked[2] is None or checked[3] is None:
        return _invalid_result("policy_denied")
    if ((cancel_event is not None and cancel_event.is_set())
            or (cancel_check is not None and _is_cancelled(cancel_check))):
        return ProcessResult("cancelled", "cancelled", None, "", False)
    _, canonical_executable, cwd, argv = checked
    invocation_executable = Path(argv[0])
    try:
        # Permission and allow-list checks use the canonical target. Recheck
        # that the authorized invocation path still resolves to that target,
        # then preserve argv[0] so venv launchers can establish their context.
        if (
            invocation_executable.resolve(strict=True) != canonical_executable
            or not invocation_executable.is_file()
            or not os.access(invocation_executable, os.X_OK)
        ):
            return _invalid_result("policy_denied")
    except (OSError, RuntimeError, ValueError):
        return _invalid_result("policy_denied")
    command = [str(invocation_executable), *argv[1:]]
    isolation = policy.candidate_isolation
    # One deadline for isolation setup, provider tunnel and process execution.
    deadline = time.monotonic() + request["timeout_seconds"]
    try:
        launch = (isolation.prepare(command, cwd, deadline_monotonic=deadline)
                  if isolation else nullcontext((command, dict(request["env"]))))
        with launch as (command, environment):
            if time.monotonic() >= deadline:
                return ProcessResult("timed_out", "timeout", None, "", False)
            if ((cancel_event is not None and cancel_event.is_set())
                    or (cancel_check is not None and _is_cancelled(cancel_check))):
                return ProcessResult("cancelled", "cancelled", None, "", False)
            try:
                process = subprocess.Popen(
                    command,
                    cwd=cwd,
                    env=environment,
                    stdin=subprocess.PIPE if "stdin_text" in request else subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE if policy.separate_stderr else subprocess.STDOUT,
                    shell=False,
                    close_fds=True,
                    start_new_session=(os.name == "posix"),
                )
            except (OSError, ValueError):
                if isolation:
                    return ProcessResult("blocked_environment", "candidate_isolation_unavailable", None, "", False)
                return ProcessResult("failed", "spawn_failed", None, "", False)

            reader = threading.Thread(target=drain_output, args=(process.stdout,), daemon=True)
            reader.start()
            stderr_reader = None
            if policy.separate_stderr:
                stderr_reader = threading.Thread(target=drain_output, args=(process.stderr, stderr_output), daemon=True)
                stderr_reader.start()
            writer = None
            if "stdin_text" in request:
                writer = threading.Thread(target=send_input,
                    args=(process.stdin, request["stdin_text"].encode("utf-8")), daemon=True)
                writer.start()
            status = None
            while process.poll() is None:
                if ((cancel_event is not None and cancel_event.is_set())
                        or (cancel_check is not None and _is_cancelled(cancel_check))):
                    status = "cancelled"
                    _terminate_process(process)
                    break
                from engine.operation_authority import permission_poll
                poll_token=permission_poll.set(True)
                try:still_authorised=_check_policy(request,policy)[0] is not None
                finally:permission_poll.reset(poll_token)
                if not still_authorised:
                    status='denied'
                    _terminate_process(process)
                    break
                if time.monotonic() >= deadline:
                    status = "timed_out"
                    _terminate_process(process)
                    break
                time.sleep(0.01)
            process.wait()
            reader.join(timeout=_TERMINATE_GRACE_SECONDS + 1)
            if stderr_reader is not None:
                stderr_reader.join(timeout=_TERMINATE_GRACE_SECONDS + 1)
            if writer is not None:
                writer.join(timeout=_TERMINATE_GRACE_SECONDS + 1)

            with output_lock:
                result_output = bytes(output).decode("utf-8", errors="ignore")
                output_truncated = truncated[0]
            if status == "cancelled":
                return ProcessResult("cancelled", "cancelled", process.returncode, result_output, output_truncated)
            if status == 'denied':
                return ProcessResult('denied','permission_revoked',process.returncode,result_output,output_truncated)
            if status == "timed_out":
                return ProcessResult("timed_out", "timeout", process.returncode, result_output, output_truncated)
            if input_failed[0]:
                return ProcessResult("failed", "stdin_delivery_failed", process.returncode, result_output,
                                     output_truncated)
            if process.returncode == 0:
                return ProcessResult("succeeded", "allowed", process.returncode, result_output, output_truncated,
                                     bytes(stderr_output).decode("utf-8", errors="replace"))
            if isolation and process.returncode == 71 and result_output.startswith("sandbox-exec:"):
                return ProcessResult("blocked_environment", "candidate_isolation_unavailable", process.returncode, result_output, output_truncated)
            return ProcessResult("failed", "process_failed", process.returncode, result_output, output_truncated,
                                 bytes(stderr_output).decode("utf-8", errors="replace"))
    except (OSError, RuntimeError, TypeError, ValueError):
        return ProcessResult("blocked_environment", "candidate_isolation_unavailable", None, "", False)

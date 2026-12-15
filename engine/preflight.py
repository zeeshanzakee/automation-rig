"""Read-only environment preflight helpers."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import errno
import http.client
import ipaddress
import os
import json
import re
import socket
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator

from engine.permissions import PermissionDecision, check_endpoint_scope
from engine.process import ProcessPolicy, run_process


_METADATA_PROBE = (
    "import importlib.metadata as m, json, sys; "
    "name=sys.argv[1]; "
    "result={'name':name,'python_version':'.'.join(map(str,sys.version_info[:3])),'executable':sys.executable,'prefix':sys.prefix}; "
    "exec(\"try:\\n result['version']=m.version(name)\\nexcept m.PackageNotFoundError:\\n result['missing']=True\"); "
    "print(json.dumps(result, sort_keys=True))"
)
_PACKAGE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_VERSION_SPECIFIER = re.compile(r"^(===|==|!=|>=|<=|>|<)\s*(\d+(?:\.\d+)*)$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_ENVIRONMENT_SCHEMA_PATH = Path(__file__).resolve().parents[1] / "contracts/development-environment.v1.schema.json"
_ENVIRONMENT_SCHEMA = json.loads(_ENVIRONMENT_SCHEMA_PATH.read_text())
Draft202012Validator.check_schema(_ENVIRONMENT_SCHEMA)
_ENVIRONMENT_VALIDATOR = Draft202012Validator(_ENVIRONMENT_SCHEMA)


@dataclass(frozen=True)
class DependencyCheck:
    status: str
    package: str
    required: str
    installed: str | None
    reason_code: str
    detail: str | None = None
    interpreter: str | None = None
    interpreter_prefix: str | None = None


@dataclass(frozen=True)
class GitWorkspaceCheck:
    status: str
    workspace: str
    repository_root: str | None
    git_dir: str | None
    common_dir: str | None
    worktree_paths: tuple[str, ...]
    current_worktree: bool | None
    linked_worktree: bool | None
    write_capability: str
    reason_code: str
    detail: str | None = None


@dataclass(frozen=True)
class LocalServiceCheck:
    status: str
    endpoint: str
    operation: str
    reason_code: str
    detail: str | None = None
    http_status: int | None = None


@dataclass(frozen=True)
class DevelopmentEnvironmentSelection:
    status: str
    purpose: str
    environment_id: str | None
    environment_path: Path | None
    interpreter: InterpreterResolution | None
    python_version: str | None
    dependency_fingerprint: str | None
    reason_code: str
    detail: str | None = None


@dataclass(frozen=True)
class InterpreterResolution:
    path: Path
    source: str
    canonical_path: Path


def resolve_interpreter(workspace: Path, explicit: str | Path | None = None) -> InterpreterResolution:
    """Resolve a Python interpreter without executing it or interpreting shell text.

    Resolution order is explicit path, workspace virtual environment, then the
    current interpreter. Relative explicit paths are resolved from ``workspace``.
    """
    workspace = Path(workspace).resolve()

    if explicit is not None:
        candidate = Path(explicit).expanduser()
        if not candidate.is_absolute():
            candidate = workspace / candidate
        return _checked(candidate, "explicit")

    if os.name == "nt":
        virtualenv = workspace / ".venv" / "Scripts" / "python.exe"
    else:
        virtualenv = workspace / ".venv" / "bin" / "python"
    if virtualenv.exists() or virtualenv.is_symlink():
        return _checked(virtualenv, "workspace_venv")

    return _checked(Path(sys.executable), "current_interpreter")


def _checked(candidate: Path, source: str) -> InterpreterResolution:
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise FileNotFoundError(f"Python interpreter candidate does not exist: {candidate}") from exc
    if not resolved.is_file():
        raise FileNotFoundError(f"Python interpreter candidate is not a file: {candidate}")
    if not os.access(resolved, os.X_OK):
        raise PermissionError(f"Python interpreter candidate is not executable: {candidate}")
    invocation_path = Path(os.path.abspath(candidate))
    return InterpreterResolution(path=invocation_path, source=source, canonical_path=resolved)


def check_dependency(
    interpreter: InterpreterResolution,
    package: str,
    required: str,
    *,
    process_policy: ProcessPolicy,
    timeout_seconds: float = 5.0,
    applicable: bool = True,
) -> DependencyCheck:
    """Check one distribution using a fixed, read-only probe in its interpreter.

    The caller supplies the existing process policy. Its executable, argv,
    workspace, environment, and permission checks remain authoritative.
    Version constraints intentionally support numeric dotted releases and the
    comparison operators used by the project's dependency declarations.
    """
    if not applicable:
        return DependencyCheck("not_applicable", str(package), str(required), None, "capability_not_required")
    if (
        not isinstance(interpreter, InterpreterResolution)
        or not isinstance(package, str)
        or not _PACKAGE_NAME.fullmatch(package)
        or not isinstance(required, str)
        or not required.strip()
        or not isinstance(timeout_seconds, (int, float))
        or isinstance(timeout_seconds, bool)
        or timeout_seconds <= 0
        or timeout_seconds > 3600
        or not isinstance(process_policy, ProcessPolicy)
    ):
        return DependencyCheck("unknown", str(package), str(required), None, "invalid_input")

    constraints = _parse_constraints(required)
    if constraints is None:
        return DependencyCheck("unknown", package, required, None, "unsupported_version_specifier")

    argv = [str(interpreter.path), "-c", _METADATA_PROBE, package]
    request: dict[str, Any] = {
        "argv": argv,
        "cwd": str(Path(process_policy.workspace_root).absolute()),
        "env": {},
        "timeout_seconds": float(timeout_seconds),
        "max_output_bytes": 4096,
    }
    result = run_process(request, policy=process_policy)
    if result.status == "timed_out":
        return DependencyCheck("blocked_environment", package, required, None, "probe_timeout", result.reason_code)
    if result.status != "succeeded":
        return DependencyCheck("blocked_environment", package, required, None, "process_policy_denied", result.reason_code)
    try:
        observed = json.loads(result.output)
    except (TypeError, json.JSONDecodeError):
        return DependencyCheck("unknown", package, required, None, "invalid_probe_output", "metadata probe returned invalid JSON")
    if not isinstance(observed, dict) or observed.get("name") != package:
        return DependencyCheck("unknown", package, required, None, "invalid_probe_output", "metadata probe result did not match the requested distribution")
    if observed.get("missing") is True:
        return DependencyCheck("failed", package, required, None, "package_missing", interpreter=observed.get("executable"), interpreter_prefix=observed.get("prefix"))
    installed = observed.get("version")
    parsed_version = _numeric_version(installed) if isinstance(installed, str) else None
    if parsed_version is None:
        return DependencyCheck("unknown", package, required, installed if isinstance(installed, str) else None, "invalid_installed_version", "installed version is not a numeric dotted release", observed.get("executable"), observed.get("prefix"))
    if not all(_compare_versions(parsed_version, operator, expected) for operator, expected in constraints):
        return DependencyCheck("failed", package, required, installed, "version_out_of_range", interpreter=observed.get("executable"), interpreter_prefix=observed.get("prefix"))
    return DependencyCheck("passed", package, required, installed, "version_satisfied", interpreter=observed.get("executable"), interpreter_prefix=observed.get("prefix"))


def _numeric_version(value: str) -> tuple[int, ...] | None:
    if not isinstance(value, str) or not re.fullmatch(r"\d+(?:\.\d+)*", value):
        return None
    parts = tuple(int(part) for part in value.split("."))
    return parts + (0,) * (3 - len(parts)) if len(parts) < 3 else parts


def _parse_constraints(value: str) -> list[tuple[str, tuple[int, ...]]] | None:
    result: list[tuple[str, tuple[int, ...]]] = []
    for raw in value.split(","):
        match = _VERSION_SPECIFIER.fullmatch(raw.strip())
        if match is None:
            return None
        version = _numeric_version(match.group(2))
        if version is None:
            return None
        result.append((match.group(1), version))
    return result or None


def _compare_versions(installed: tuple[int, ...], operator: str, expected: tuple[int, ...]) -> bool:
    width = max(len(installed), len(expected))
    left = installed + (0,) * (width - len(installed))
    right = expected + (0,) * (width - len(expected))
    return {
        "===": left == right,
        "==": left == right,
        "!=": left != right,
        ">=": left >= right,
        "<=": left <= right,
        ">": left > right,
        "<": left < right,
    }[operator]


def inspect_git_workspace(
    workspace: str | Path,
    git_executable: str | Path,
    *,
    process_policy: ProcessPolicy,
    timeout_seconds: float = 5.0,
) -> GitWorkspaceCheck:
    """Read Git and linked-worktree identity without changing repository state.

    Write capability is always reported as unknown: these probes only inspect
    metadata and never infer write access from a successful read.
    """
    try:
        workspace_path = Path(workspace).expanduser().resolve(strict=True)
        executable = Path(git_executable).expanduser().resolve(strict=True)
    except (OSError, RuntimeError, TypeError, ValueError):
        return _git_failure("failed", "invalid_workspace_or_executable", str(workspace), "workspace or Git executable does not resolve")
    if not workspace_path.is_dir() or not executable.is_file() or not os.access(executable, os.X_OK):
        return _git_failure("failed", "invalid_workspace_or_executable", str(workspace_path), "workspace must be a directory and Git must be executable")
    if (
        not isinstance(process_policy, ProcessPolicy)
        or not isinstance(timeout_seconds, (int, float))
        or isinstance(timeout_seconds, bool)
        or timeout_seconds <= 0
        or timeout_seconds > 3600
    ):
        return _git_failure("unknown", "invalid_input", str(workspace_path), "process policy or timeout is invalid")

    commands = (
        ("rev-parse", "--show-toplevel"),
        ("rev-parse", "--absolute-git-dir"),
        ("rev-parse", "--git-common-dir"),
        ("worktree", "list", "--porcelain"),
    )
    outputs: list[str] = []
    for args in commands:
        argv = [str(executable), "-C", str(workspace_path), *args]
        result = run_process(
            {
                "argv": argv,
                "cwd": str(workspace_path),
                "env": {},
                "timeout_seconds": float(timeout_seconds),
                "max_output_bytes": 16384,
            },
            policy=process_policy,
        )
        if result.status == "timed_out":
            return _git_failure("blocked", "git_probe_timeout", str(workspace_path), result.reason_code)
        if result.status in {"denied", "cancelled"}:
            return _git_failure("blocked", "process_permission_denied", str(workspace_path), result.reason_code)
        if result.status != "succeeded":
            return _git_failure("failed", "git_metadata_unavailable", str(workspace_path), result.output.strip() or result.reason_code)
        outputs.append(result.output.strip())

    repository_root = _resolve_git_output_path(_last_nonempty_line(outputs[0]), workspace_path)
    git_dir = _resolve_git_output_path(_last_nonempty_line(outputs[1]), workspace_path)
    common_dir = _resolve_git_output_path(_last_nonempty_line(outputs[2]), workspace_path)
    worktree_paths = _parse_worktree_paths(outputs[3])
    if repository_root is None or git_dir is None or common_dir is None or worktree_paths is None:
        return _git_failure("unknown", "invalid_git_metadata", str(workspace_path), "Git returned malformed metadata")
    current_path = str(workspace_path)
    if current_path not in worktree_paths:
        return GitWorkspaceCheck(
            "unknown", current_path, repository_root, git_dir, common_dir,
            tuple(worktree_paths), False, None, "unknown", "worktree_not_listed",
            "resolved workspace was not present in git worktree list output",
        )
    common_worktrees = Path(common_dir) / "worktrees"
    linked = Path(git_dir).parent == common_worktrees
    return GitWorkspaceCheck(
        "identified", current_path, repository_root, git_dir, common_dir,
        tuple(worktree_paths), True, linked, "unknown", "git_metadata_identified",
    )


def _git_failure(status: str, reason_code: str, workspace: str, detail: str | None) -> GitWorkspaceCheck:
    return GitWorkspaceCheck(
        status, workspace, None, None, None, (), None, None, "unknown", reason_code, detail,
    )


def _resolve_git_output_path(value: str, workspace: Path) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    candidate = Path(value.strip())
    if not candidate.is_absolute():
        candidate = workspace / candidate
    try:
        return str(candidate.resolve(strict=True))
    except (OSError, RuntimeError, ValueError):
        return None


def _last_nonempty_line(value: str) -> str:
    return next((line.strip() for line in reversed(value.splitlines()) if line.strip()), "")


def _parse_worktree_paths(output: str) -> list[str] | None:
    if not isinstance(output, str):
        return None
    result: list[str] = []
    for block in output.split("\n\n"):
        for line in block.splitlines():
            if line.startswith("worktree "):
                raw = line[len("worktree "):].strip()
                if not raw:
                    return None
                try:
                    result.append(str(Path(raw).resolve(strict=True)))
                except (OSError, RuntimeError, ValueError):
                    return None
                break
    return result or None


def probe_loopback_port(
    host: str,
    port: int,
    *,
    operation: str,
    permission_check: Callable[[dict[str, Any]], PermissionDecision] | None,
    timeout_seconds: float = 2.0,
    applicable: bool = True,
) -> LocalServiceCheck:
    """Probe one explicit loopback address and port; never scan a range."""
    endpoint = f"{host}:{port}"
    if not applicable:
        return LocalServiceCheck("not_applicable", endpoint, str(operation), "service_not_required")
    address = _validated_loopback(host)
    if (
        address is None
        or not isinstance(port, int)
        or isinstance(port, bool)
        or not 1 <= port <= 65535
        or not isinstance(operation, str)
        or operation not in {"bind", "connect"}
        or not _valid_timeout(timeout_seconds)
    ):
        return LocalServiceCheck("unknown", endpoint, str(operation), "invalid_input")
    scope = {
        "resource": "local_socket",
        "host": address.compressed,
        "port": str(port),
        "operation": operation,
    }
    denial = _authorize_local_network(permission_check, scope, endpoint, operation)
    if denial is not None:
        return denial
    family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
    sockaddr = (address.compressed, port, 0, 0) if family == socket.AF_INET6 else (address.compressed, port)
    try:
        with socket.socket(family, socket.SOCK_STREAM) as connection:
            connection.settimeout(float(timeout_seconds))
            if operation == "bind":
                connection.bind(sockaddr)
                return LocalServiceCheck("available", endpoint, operation, "bind_succeeded")
            connection.connect(sockaddr)
            return LocalServiceCheck("reachable", endpoint, operation, "connection_succeeded")
    except OSError as exc:
        return _socket_error(endpoint, operation, exc)


def check_local_http_heartbeat(
    endpoint: str,
    *,
    allowed_endpoints: Sequence[str],
    permission_check: Callable[[dict[str, Any]], PermissionDecision] | None,
    timeout_seconds: float = 2.0,
    applicable: bool = True,
) -> LocalServiceCheck:
    """GET one explicitly allowed numeric-loopback HTTP heartbeat endpoint.

    Redirects are never followed and hostnames are rejected so this helper
    cannot resolve or contact an external destination.
    """
    if not applicable:
        return LocalServiceCheck("not_applicable", str(endpoint), "http_get", "service_not_required")
    parsed = _parse_loopback_http_endpoint(endpoint)
    if parsed is None or not _valid_timeout(timeout_seconds):
        return LocalServiceCheck("unknown", str(endpoint), "http_get", "invalid_endpoint")
    decision = check_endpoint_scope(endpoint, allowed_endpoints=allowed_endpoints, allow_redirects=False)
    if not decision.allowed:
        return LocalServiceCheck("blocked_environment", endpoint, "http_get", "endpoint_scope_denied", decision.reason_code)
    address, port, path = parsed
    scope = {"resource": "local_socket", "endpoint": endpoint, "operation": "http_get"}
    denial = _authorize_local_network(permission_check, scope, endpoint, "http_get")
    if denial is not None:
        return denial
    connection = http.client.HTTPConnection(address.compressed, port, timeout=float(timeout_seconds))
    try:
        connection.request("GET", path, headers={"Connection": "close"})
        response = connection.getresponse()
        response.read(65536)
        if 200 <= response.status < 300:
            return LocalServiceCheck("reachable", endpoint, "http_get", "heartbeat_reachable", http_status=response.status)
        if 300 <= response.status < 400:
            return LocalServiceCheck("failed", endpoint, "http_get", "redirect_not_followed", http_status=response.status)
        return LocalServiceCheck("failed", endpoint, "http_get", "unexpected_http_status", http_status=response.status)
    except OSError as exc:
        return _socket_error(endpoint, "http_get", exc)
    except http.client.HTTPException as exc:
        return LocalServiceCheck("failed", endpoint, "http_get", "http_protocol_error", str(exc))
    finally:
        connection.close()


def _validated_loopback(host: object) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    if not isinstance(host, str):
        return None
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return None
    return address if address.is_loopback else None


def _parse_loopback_http_endpoint(endpoint: object) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, int, str] | None:
    if not isinstance(endpoint, str):
        return None
    try:
        parsed = urlsplit(endpoint)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    address = _validated_loopback(host)
    if (
        parsed.scheme.lower() != "http"
        or address is None
        or port is None
        or not 1 <= port <= 65535
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or any(ord(character) < 32 or ord(character) == 127 for character in endpoint)
    ):
        return None
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    return address, port, path


def _valid_timeout(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value <= 60


def _authorize_local_network(
    permission_check: Callable[[dict[str, Any]], PermissionDecision] | None,
    scope: dict[str, str],
    endpoint: str,
    operation: str,
) -> LocalServiceCheck | None:
    if not callable(permission_check):
        return LocalServiceCheck("blocked_environment", endpoint, operation, "permission_unavailable")
    try:
        decision = permission_check({"permission": "network.local", "scope": scope})
    except Exception:
        decision = None
    if not isinstance(decision, PermissionDecision) or not decision.allowed or decision.reason_code != "allowed":
        reason = decision.reason_code if isinstance(decision, PermissionDecision) else "permission_unavailable"
        return LocalServiceCheck("blocked_environment", endpoint, operation, "permission_denied", reason)
    return None


def _socket_error(endpoint: str, operation: str, error: OSError) -> LocalServiceCheck:
    if error.errno == errno.EADDRINUSE:
        return LocalServiceCheck("occupied", endpoint, operation, "address_in_use", str(error))
    if error.errno in {errno.EPERM, errno.EACCES}:
        return LocalServiceCheck("blocked_environment", endpoint, operation, "socket_permission_denied", str(error))
    if error.errno == errno.ECONNREFUSED:
        return LocalServiceCheck("failed", endpoint, operation, "connection_refused", str(error))
    if error.errno in {errno.ETIMEDOUT, getattr(errno, "EHOSTUNREACH", -1), getattr(errno, "ENETUNREACH", -1)}:
        return LocalServiceCheck("blocked_environment", endpoint, operation, "socket_unavailable", str(error))
    return LocalServiceCheck("failed", endpoint, operation, "socket_error", str(error))


def select_development_environment(
    manifest: object,
    workspace: str | Path,
    *,
    purpose: str,
    python_version: str,
    dependency_fingerprint: str,
) -> DevelopmentEnvironmentSelection:
    """Select an existing isolated venv by exact Python/dependency identity.

    This is read-only: a mismatch asks for a separate environment, and no
    environment is created, modified or populated.
    """
    if (
        not isinstance(purpose, str)
        or purpose not in {"runtime", "experimental"}
        or not isinstance(python_version, str)
        or not re.fullmatch(r"\d+\.\d+\.\d+", python_version)
        or not isinstance(dependency_fingerprint, str)
        or not _SHA256.fullmatch(dependency_fingerprint)
    ):
        return DevelopmentEnvironmentSelection("failed", str(purpose), None, None, None, None, None, "invalid_input")
    errors = list(_ENVIRONMENT_VALIDATOR.iter_errors(manifest))
    if errors or not isinstance(manifest, dict):
        detail = min(errors, key=lambda item: (len(item.absolute_path), str(item.message))).message if errors else "manifest must be an object"
        return DevelopmentEnvironmentSelection("failed", purpose, None, None, None, None, None, "invalid_manifest", detail)
    try:
        workspace_path = Path(workspace).expanduser().resolve(strict=True)
    except (OSError, RuntimeError, TypeError, ValueError):
        return DevelopmentEnvironmentSelection("blocked", purpose, None, None, None, None, None, "workspace_unavailable")
    if not workspace_path.is_dir():
        return DevelopmentEnvironmentSelection("blocked", purpose, None, None, None, None, None, "workspace_unavailable")

    entries = manifest["environments"]
    identifiers = [item["id"] for item in entries]
    if len(identifiers) != len(set(identifiers)):
        return DevelopmentEnvironmentSelection("failed", purpose, None, None, None, None, None, "duplicate_environment_id")
    registered_paths: dict[Path, str] = {}
    normalized: dict[str, Path] = {}
    for item in entries:
        raw_path = Path(item["path"]).expanduser()
        raw_interpreter = Path(item["interpreter"]).expanduser()
        if not raw_path.is_absolute() or not raw_interpreter.is_absolute():
            return DevelopmentEnvironmentSelection("failed", purpose, item["id"], None, None, item["python_version"], item["dependency_fingerprint"], "environment_path_not_absolute")
        resolved_path = raw_path.resolve(strict=False)
        invocation_interpreter = Path(os.path.abspath(raw_interpreter))
        if not resolved_path.is_relative_to(workspace_path) or not invocation_interpreter.is_relative_to(resolved_path):
            return DevelopmentEnvironmentSelection("failed", purpose, item["id"], None, None, item["python_version"], item["dependency_fingerprint"], "environment_path_out_of_scope")
        prior_purpose = registered_paths.get(resolved_path)
        if prior_purpose is not None and prior_purpose != item["purpose"]:
            return DevelopmentEnvironmentSelection("failed", purpose, item["id"], resolved_path, None, item["python_version"], item["dependency_fingerprint"], "runtime_experimental_path_collision")
        if prior_purpose is not None:
            return DevelopmentEnvironmentSelection("failed", purpose, item["id"], resolved_path, None, item["python_version"], item["dependency_fingerprint"], "duplicate_environment_path")
        registered_paths[resolved_path] = item["purpose"]
        normalized[item["id"]] = resolved_path

    candidates = [item for item in entries if item["purpose"] == purpose]
    if not candidates:
        return DevelopmentEnvironmentSelection("blocked", purpose, None, None, None, None, None, "environment_missing")
    compatible = [
        item for item in candidates
        if item["python_version"] == python_version
        and item["dependency_fingerprint"] == dependency_fingerprint
    ]
    if not compatible:
        return DevelopmentEnvironmentSelection("separate_environment_required", purpose, None, None, None, python_version, dependency_fingerprint, "environment_identity_mismatch")
    if len(compatible) > 1:
        return DevelopmentEnvironmentSelection("failed", purpose, None, None, None, python_version, dependency_fingerprint, "ambiguous_environment")
    selected = compatible[0]
    environment_path = normalized[selected["id"]]
    if not environment_path.is_dir():
        return DevelopmentEnvironmentSelection("blocked", purpose, selected["id"], environment_path, None, selected["python_version"], selected["dependency_fingerprint"], "environment_missing")
    try:
        interpreter = resolve_interpreter(workspace_path, selected["interpreter"])
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        return DevelopmentEnvironmentSelection("blocked", purpose, selected["id"], environment_path, None, selected["python_version"], selected["dependency_fingerprint"], "interpreter_unavailable", str(exc))
    if not interpreter.path.is_relative_to(environment_path):
        return DevelopmentEnvironmentSelection("failed", purpose, selected["id"], environment_path, None, selected["python_version"], selected["dependency_fingerprint"], "interpreter_out_of_scope")
    return DevelopmentEnvironmentSelection(
        "reusable", purpose, selected["id"], environment_path, interpreter,
        selected["python_version"], selected["dependency_fingerprint"], "environment_identity_matched",
    )

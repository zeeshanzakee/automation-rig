"""Deterministic evaluation of already validated permission grants."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
import ipaddress
import os
from os import fspath
from pathlib import Path, PurePath
from typing import Any, Protocol
from urllib.parse import urlsplit


GRANT_LAYERS = ("agent", "workflow", "workspace")


@dataclass(frozen=True)
class PermissionDecision:
    allowed: bool
    reason_code: str
    approval_binding: tuple[str, tuple[tuple[str, str], ...], str] | None = field(
        default=None, repr=False, compare=False
    )

    def to_record(self) -> dict[str, str]:
        """Return a safe, stable decision record without request or secret data."""
        return {
            "decision": "allow" if self.allowed else "deny",
            "reason_code": self.reason_code,
        }


@dataclass(frozen=True)
class FilesystemScopeDecision:
    allowed: bool
    reason_code: str
    canonical_path: Path | None = None

    def to_record(self) -> dict[str, str]:
        return PermissionDecision(self.allowed, self.reason_code).to_record()


class ApprovalLookup(Protocol):
    """Trusted read-only interface to the approval repository."""

    def lookup(self, approval_ref: str) -> Mapping[str, Any] | None:
        """Return the referenced approval record, or None if it is absent."""


def _decision(
    allowed: bool,
    reason_code: str,
    approval_binding: tuple[str, tuple[tuple[str, str], ...], str] | None = None,
) -> PermissionDecision:
    return PermissionDecision(allowed=allowed, reason_code=reason_code, approval_binding=approval_binding)


def _timestamp(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _well_formed_grant(grant: Any) -> bool:
    if not isinstance(grant, Mapping):
        return False
    if not all(isinstance(grant.get(key), str) and grant[key] for key in (
        "principal", "workflow", "workspace", "permission", "effect"
    )):
        return False
    if grant["effect"] not in {"allow", "deny"}:
        return False
    scope = grant.get("scope")
    if (
        not isinstance(scope, Mapping)
        or not scope
        or not all(isinstance(value, str) and value and "*" not in value for value in scope.values())
        or not isinstance(scope.get("resource"), str)
    ):
        return False
    validity = grant.get("validity")
    if not isinstance(validity, Mapping) or _timestamp(validity.get("expires_at")) is None:
        return False
    if "approval_ref" in grant and (not isinstance(grant["approval_ref"], str) or not grant["approval_ref"]):
        return False
    inherited=grant.get('envelope_approval')
    if inherited is not None and (not isinstance(inherited,Mapping)
            or set(inherited)!={'resource','session_id','path'} or inherited.get('resource')!='runtime_grants'
            or any(not isinstance(v,str) or not v for v in inherited.values())
            or not grant.get('approval_ref')):
        return False
    return validity.get("not_before") is None or _timestamp(validity.get("not_before")) is not None


def _matches_request(
    grant: Mapping[str, Any],
    *,
    principal: str,
    workflow: str,
    workspace: str,
    permission: str,
    scope: Mapping[str, str],
) -> bool:
    return (
        grant["principal"] == principal
        and grant["workflow"] == workflow
        and grant["workspace"] == workspace
        and grant["permission"] == permission
        and dict(grant["scope"]) == dict(scope)
    )


def evaluate_permission(
    *,
    principal: str,
    workflow: str,
    workspace: str,
    permission: str,
    scope: Mapping[str, str],
    grant_sets: Mapping[str, Sequence[Mapping[str, Any]]],
    tool_registration: Mapping[str, Any],
    now: datetime | None = None,
    approval_repository: ApprovalLookup | None = None,
    approval_required: bool = False,
    fingerprint: str | None = None,
) -> PermissionDecision:
    """Require an active registered tool and matching allows at every layer.

    ``grant_sets`` is supplied by the trusted grant store and has one sequence
    for each of ``agent``, ``workflow`` and ``workspace``. Grant validity is
    evaluated at ``now`` (UTC now by default). Scope matching is exact here;
    canonical resource containment is handled by the resource-scope task.
    """
    if not all(isinstance(value, str) and value for value in (
        principal, workflow, workspace, permission
    )) or not isinstance(scope, Mapping) or not scope:
        return _decision(False, "invalid_request")

    if not isinstance(tool_registration, Mapping) or not tool_registration.get("id"):
        return _decision(False, "tool_not_registered")
    if tool_registration.get("status") != "active":
        return _decision(False, "tool_not_active")
    declared_permissions = tool_registration.get("permissions")
    if not isinstance(declared_permissions, Sequence) or isinstance(declared_permissions, (str, bytes)):
        return _decision(False, "tool_not_registered")
    if permission not in declared_permissions:
        return _decision(False, "permission_not_declared")

    if not isinstance(grant_sets, Mapping) or any(layer not in grant_sets for layer in GRANT_LAYERS):
        return _decision(False, "missing_grant_layer")
    if any(
        not isinstance(grant_sets[layer], Sequence)
        or isinstance(grant_sets[layer], (str, bytes))
        for layer in GRANT_LAYERS
    ):
        return _decision(False, "invalid_grant_sets")

    grants_by_layer = {layer: grant_sets[layer] for layer in GRANT_LAYERS}
    if any(not _well_formed_grant(grant) for grants in grants_by_layer.values() for grant in grants):
        return _decision(False, "invalid_grant")

    request_time = _timestamp(now) if now is not None else datetime.now(timezone.utc)
    if request_time is None:
        return _decision(False, "invalid_request_time")

    matching: dict[str, list[Mapping[str, Any]]] = {}
    for layer, grants in grants_by_layer.items():
        matching[layer] = [
            grant for grant in grants
            if _matches_request(
                grant,
                principal=principal,
                workflow=workflow,
                workspace=workspace,
                permission=permission,
                scope=scope,
            )
        ]

    for grants in matching.values():
        for grant in grants:
            if grant["effect"] == "deny" and _is_current(grant, request_time):
                return _decision(False, "explicit_deny")

    active_allows: dict[str, list[Mapping[str, Any]]] = {}
    for layer in GRANT_LAYERS:
        layer_matches = matching[layer]
        current_allows = [
            grant for grant in layer_matches
            if grant["effect"] == "allow" and _is_current(grant, request_time)
        ]
        if current_allows:
            active_allows[layer] = current_allows
            continue
        if any(
            grant["effect"] == "allow"
            and _timestamp(grant["validity"].get("expires_at")) <= request_time
            for grant in layer_matches
        ):
            return _decision(False, "grant_expired")
        if any(
            grant["effect"] == "allow"
            and _not_yet_valid(grant, request_time)
            for grant in layer_matches
        ):
            return _decision(False, "grant_not_yet_valid")
        return _decision(False, "grant_missing")

    approval_refs = sorted({
        grant["approval_ref"]
        for grants in active_allows.values()
        for grant in grants
        if grant.get("approval_ref") is not None
    })
    if approval_required and not approval_refs:
        return _decision(False, "approval_required")
    if approval_refs and approval_repository is None:
        return _decision(False, "approval_store_unavailable")
    if approval_refs and (not isinstance(fingerprint, str) or not fingerprint):
        return _decision(False, "approval_context_mismatch")
    # An operator may approve one exact envelope instead of every capability.
    # The validated runtime grant store checks each inherited grant against the
    # corresponding immutable envelope receipt; the evaluator still checks the
    # live approval and exact operation scope on every use.
    checked = set()
    for grants in active_allows.values():
        for grant in grants:
            approval_ref = grant.get('approval_ref')
            if approval_ref is None:
                continue
            inherited = grant.get('envelope_approval')
            if inherited is not None:
                if (not isinstance(inherited, Mapping) or set(inherited)!={'resource','session_id','path'}
                        or inherited.get('resource')!='runtime_grants'
                        or grant.get('provenance')!=f'operator envelope {fingerprint}'
                        or not str(grant.get('grant_id','')).startswith(f'envelope-{fingerprint}-')):
                    return _decision(False,'approval_context_mismatch')
                approval_principal, approval_action, approval_scope = 'operator_runtime','filesystem.write',inherited
            else:
                approval_principal, approval_action, approval_scope = principal,permission,scope
            key=(approval_ref,approval_principal,approval_action,tuple(sorted(approval_scope.items())))
            if key in checked:
                continue
            checked.add(key)
            reason = _check_approval(approval_repository,approval_ref,principal=approval_principal,
                action=approval_action,resource=approval_scope,fingerprint=fingerprint,now=request_time)
            if reason is not None:
                return _decision(False, reason)

    binding = None
    if approval_refs and fingerprint is not None:
        binding = (permission, tuple(sorted(scope.items())), fingerprint)
    return _decision(True, "allowed", binding)


def _check_approval(
    repository: ApprovalLookup | None,
    approval_ref: str,
    *,
    principal: str,
    action: str,
    resource: Mapping[str, str],
    fingerprint: str | None,
    now: datetime,
) -> str | None:
    if repository is None:
        return "approval_store_unavailable"
    try:
        approval = repository.lookup(approval_ref)
    except Exception:
        # Never return repository exception text; it may contain credentials.
        return "approval_store_unavailable"
    if approval is None:
        return "approval_not_found"
    if not isinstance(approval, Mapping):
        return "approval_invalid"
    approved_by = approval.get("approved_by")
    if isinstance(approved_by, str) and approved_by == principal:
        return "self_approval"
    expires_at = _timestamp(approval.get("expires_at"))
    if expires_at is None:
        return "approval_invalid"
    if now >= expires_at:
        return "approval_expired"
    if (
        approval.get("approval_ref") != approval_ref
        or approval.get("principal") != principal
        or approval.get("action") != action
        or approval.get("resource") != dict(resource)
        or approval.get("fingerprint") != fingerprint
        or not isinstance(approved_by, str)
        or not approved_by
    ):
        return "approval_context_mismatch"
    return None


def _is_current(grant: Mapping[str, Any], now: datetime) -> bool:
    validity = grant["validity"]
    expires_at = _timestamp(validity.get("expires_at"))
    not_before = _timestamp(validity.get("not_before")) if validity.get("not_before") is not None else None
    return (
        expires_at is not None
        and now < expires_at
        and (validity.get("not_before") is None or (not_before is not None and now >= not_before))
    )


def _not_yet_valid(grant: Mapping[str, Any], now: datetime) -> bool:
    value = grant["validity"].get("not_before")
    not_before = _timestamp(value) if value is not None else None
    return not_before is not None and now < not_before


def check_filesystem_scope(
    path: str | Path,
    *,
    workspace_root: str | Path,
    grant_root: str | Path,
    operation: str,
    approval: PermissionDecision | None = None,
    fingerprint: str | None = None,
) -> FilesystemScopeDecision:
    """Resolve and check one filesystem resource against workspace and grant roots.

    Relative target and grant paths are rooted at ``workspace_root``. Existing
    symlink ancestors are resolved even when the final destination is missing.
    This function performs no filesystem side effect: the caller must run it
    again immediately before each side effect. A race remains possible between
    this check and the operation; the operating-system sandbox remains the
    authoritative boundary.
    """
    from engine.platform_support import native_effects_supported
    if not native_effects_supported():
        return FilesystemScopeDecision(False, "platform_native_effects_unavailable")
    if operation not in {
        "filesystem.read", "filesystem.write", "filesystem.create",
        "filesystem.delete", "filesystem.discover",
    }:
        return FilesystemScopeDecision(False, "invalid_request")

    try:
        supplied_root = Path(fspath(workspace_root)).absolute()
        canonical_root = supplied_root.resolve(strict=True)
        if not canonical_root.is_dir():
            return FilesystemScopeDecision(False, "invalid_request")
        target_input = Path(fspath(path))
        grant_input = Path(fspath(grant_root))
    except (OSError, RuntimeError, TypeError, ValueError):
        return FilesystemScopeDecision(False, "invalid_request")

    if not target_input.parts or ".." in PurePath(target_input).parts:
        return FilesystemScopeDecision(False, "explicit_deny")
    if ".." in PurePath(grant_input).parts:
        return FilesystemScopeDecision(False, "explicit_deny")

    # Retain the requested relative name for protected-path checks even when a
    # symlink would resolve it elsewhere within the workspace.
    if target_input.is_absolute():
        try:
            relative_target = target_input.absolute().relative_to(supplied_root)
        except ValueError:
            relative_target = None
        target_candidate = target_input
    else:
        relative_target = target_input
        target_candidate = canonical_root / target_input

    grant_candidate = grant_input if grant_input.is_absolute() else canonical_root / grant_input
    try:
        canonical_grant = grant_candidate.resolve(strict=False)
        canonical_target = target_candidate.resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        return FilesystemScopeDecision(False, "explicit_deny")

    if not _within(canonical_grant, canonical_root):
        return FilesystemScopeDecision(False, "explicit_deny")
    if not _within(canonical_target, canonical_root) or not _within(canonical_target, canonical_grant):
        return FilesystemScopeDecision(False, "explicit_deny")

    protected_relative = PurePath("governance") / "constitution.md"
    is_constitution = (
        relative_target is not None and PurePath(relative_target) == protected_relative
    ) or canonical_target == canonical_root / "governance" / "constitution.md"
    mutating = operation in {"filesystem.write", "filesystem.create", "filesystem.delete"}
    expected_approval_binding = (
        operation,
        tuple(sorted({"resource": "filesystem", "path": str(canonical_target)}.items())),
        fingerprint,
    )
    if is_constitution and mutating and not (
        isinstance(approval, PermissionDecision)
        and approval.allowed
        and approval.reason_code == "allowed"
        and fingerprint
        and approval.approval_binding == expected_approval_binding
    ):
        return FilesystemScopeDecision(False, "approval_required")

    return FilesystemScopeDecision(True, "allowed", canonical_target)


def _within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def check_git_scope(
    repository: str | Path,
    *,
    expected_common_dir: str | Path,
    allowed_refs: Sequence[str],
) -> PermissionDecision:
    """Authorize a repository by canonical Git common-dir and exact HEAD ref."""
    if not isinstance(allowed_refs, Sequence) or isinstance(allowed_refs, (str, bytes)):
        return _decision(False, "invalid_request")
    if any(not _valid_branch_ref(ref) for ref in allowed_refs):
        return _decision(False, "invalid_request")

    try:
        repo = Path(fspath(repository)).resolve(strict=True)
        expected_common = Path(fspath(expected_common_dir)).resolve(strict=True)
        if not repo.is_dir() or not expected_common.is_dir():
            return _decision(False, "invalid_request")
        marker = repo / ".git"
        if marker.is_dir():
            git_dir = marker.resolve(strict=True)
        elif marker.is_file():
            marker_text = marker.read_text().strip()
            if not marker_text.startswith("gitdir:"):
                return _decision(False, "invalid_request")
            git_dir_value = marker_text[len("gitdir:"):].strip()
            if not git_dir_value:
                return _decision(False, "invalid_request")
            git_dir_candidate = Path(git_dir_value)
            if not git_dir_candidate.is_absolute():
                git_dir_candidate = repo / git_dir_candidate
            git_dir = git_dir_candidate.resolve(strict=True)
        else:
            return _decision(False, "explicit_deny")
        if not git_dir.is_dir():
            return _decision(False, "invalid_request")

        commondir_file = git_dir / "commondir"
        if commondir_file.exists():
            commondir_value = commondir_file.read_text().strip()
            if not commondir_value:
                return _decision(False, "invalid_request")
            commondir_candidate = Path(commondir_value)
            if not commondir_candidate.is_absolute():
                commondir_candidate = git_dir / commondir_candidate
            common_dir = commondir_candidate.resolve(strict=True)
        else:
            common_dir = git_dir
        if not common_dir.is_dir():
            return _decision(False, "invalid_request")
        head = (git_dir / "HEAD").read_text().strip()
    except (OSError, RuntimeError, TypeError, ValueError):
        return _decision(False, "invalid_request")

    if common_dir != expected_common:
        return _decision(False, "explicit_deny")
    if not head.startswith("ref: "):
        return _decision(False, "explicit_deny")
    current_ref = head[len("ref: "):].strip()
    if current_ref not in allowed_refs:
        return _decision(False, "explicit_deny")
    return _decision(True, "allowed")


def _valid_branch_ref(ref: Any) -> bool:
    if not isinstance(ref, str) or not ref.startswith("refs/heads/"):
        return False
    if any(ord(char) < 0x20 or char in " ~^:?*[\\" for char in ref):
        return False
    if ".." in ref or "@{" in ref or "//" in ref or ref.endswith(("/", ".")):
        return False
    components = ref.split("/")
    return all(
        component
        and not component.startswith(".")
        and not component.endswith(".")
        and not component.lower().endswith(".lock")
        for component in components
    )


def check_executable_scope(
    executable: str | Path,
    argv: Sequence[str],
    *,
    allowed_executables: Sequence[str | Path],
    allowed_argv: Sequence[Sequence[str]],
) -> PermissionDecision:
    """Check canonical executable identity and an exact argv allowlist rule."""
    if (
        not isinstance(argv, Sequence)
        or isinstance(argv, (str, bytes))
        or not all(isinstance(value, str) and "\x00" not in value for value in argv)
        or not isinstance(allowed_executables, Sequence)
        or isinstance(allowed_executables, (str, bytes))
        or not isinstance(allowed_argv, Sequence)
        or isinstance(allowed_argv, (str, bytes))
    ):
        return _decision(False, "invalid_request")

    try:
        candidate = Path(fspath(executable)).resolve(strict=True)
        if not candidate.is_file() or not os.access(candidate, os.X_OK):
            return _decision(False, "explicit_deny")
        allowed_paths = set()
        for value in allowed_executables:
            allowed = Path(fspath(value))
            if not allowed.is_absolute():
                return _decision(False, "invalid_request")
            canonical_allowed = allowed.resolve(strict=True)
            if not canonical_allowed.is_file() or not os.access(canonical_allowed, os.X_OK):
                return _decision(False, "invalid_request")
            allowed_paths.add(canonical_allowed)
    except (OSError, RuntimeError, TypeError, ValueError):
        return _decision(False, "invalid_request")

    if candidate not in allowed_paths:
        return _decision(False, "explicit_deny")
    for rule in allowed_argv:
        if (
            not isinstance(rule, Sequence)
            or isinstance(rule, (str, bytes))
            or not all(isinstance(value, str) and "\x00" not in value for value in rule)
        ):
            return _decision(False, "invalid_request")
    if not any(tuple(argv) == tuple(rule) for rule in allowed_argv):
        return _decision(False, "explicit_deny")
    return _decision(True, "allowed")


def _endpoint_origin(value: str) -> tuple[str, str, int] | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme.lower() not in {"http", "https"}
            or not parsed.hostname
            or parsed.port is None
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
        ):
            return None
        port = parsed.port
        if not 1 <= port <= 65535:
            return None
        hostname = parsed.hostname.rstrip(".")
        try:
            host = ipaddress.ip_address(hostname).compressed.lower()
        except ValueError:
            host = hostname.encode("idna").decode("ascii").lower()
        if not host:
            return None
        return parsed.scheme.lower(), host, port
    except (UnicodeError, ValueError):
        return None


def check_endpoint_scope(
    endpoint: str,
    *,
    allowed_endpoints: Sequence[str],
    redirect_to: str | None = None,
    allow_redirects: bool = False,
) -> PermissionDecision:
    """Match explicit endpoint origins and deny unapproved redirects."""
    if (
        not isinstance(endpoint, str)
        or not isinstance(allowed_endpoints, Sequence)
        or isinstance(allowed_endpoints, (str, bytes))
        or not isinstance(allow_redirects, bool)
        or (redirect_to is not None and not isinstance(redirect_to, str))
    ):
        return _decision(False, "invalid_request")
    requested_origin = _endpoint_origin(endpoint)
    allowed_origins = [_endpoint_origin(value) for value in allowed_endpoints]
    if requested_origin is None or any(origin is None for origin in allowed_origins):
        return _decision(False, "invalid_request")
    if requested_origin not in allowed_origins:
        return _decision(False, "explicit_deny")
    if redirect_to is not None:
        if not allow_redirects:
            return _decision(False, "explicit_deny")
        redirected_origin = _endpoint_origin(redirect_to)
        if redirected_origin is None:
            return _decision(False, "invalid_request")
        if redirected_origin not in allowed_origins:
            return _decision(False, "explicit_deny")
    return _decision(True, "allowed")

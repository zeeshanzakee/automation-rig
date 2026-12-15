"""Trusted candidate-only release manifest preparation tool."""

from __future__ import annotations

import json
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
from typing import Any, Mapping

from engine.release import build_candidate_manifest

ROOT = Path(__file__).resolve().parents[2]
_HASH = re.compile(r"^[0-9a-f]{64}$")
_RELEASE_ID = re.compile(r"^REL-[A-Za-z0-9._-]+$")


def _safe_file(root: Path, reference: object, *, evidence: bool) -> Path | None:
    if not isinstance(reference, str) or "\\" in reference:
        return None
    relative = PurePosixPath(reference)
    if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
        return None
    if len(relative.parts) < 5 or relative.parts[:2] != ("rig-build", "builds"):
        return None
    if evidence and (relative.parts[3] != "evidence" or relative.suffix != ".json"):
        return None
    current = root
    try:
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                return None
        resolved = current.resolve(strict=True)
        resolved.relative_to(root)
        return resolved if resolved.is_file() else None
    except (OSError, RuntimeError, ValueError):
        return None


def _write_immutable(path: Path, content: bytes) -> str:
    if path.exists():
        if path.is_symlink() or not path.is_file():
            return "manifest_path_invalid"
        try:
            return "manifest_already_prepared" if path.read_bytes() == content else "manifest_conflict"
        except OSError:
            return "manifest_write_failed"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        return "manifest_prepared"
    except FileExistsError:
        return _write_immutable(path, content)
    except OSError:
        return "manifest_write_failed"


def _ensure_output_directory(root: Path, reference: str) -> Path:
    relative = PurePosixPath(reference)
    if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
        raise ValueError("manifest_output_invalid")
    current = root
    for part in relative.parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise ValueError("manifest_output_invalid")
        if not current.exists():
            current.mkdir()
        if current.is_symlink() or not current.is_dir():
            raise ValueError("manifest_output_invalid")
    current.resolve(strict=True).relative_to(root.resolve(strict=True))
    return current / relative.parts[-1]


def _result(status: str, reason: str, release_id: str | None = None,
            manifest_ref: str | None = None, candidate_fingerprint: str | None = None) -> dict[str, Any]:
    return {
        "status": status, "reason_code": reason, "release_id": release_id,
        "manifest_ref": manifest_ref, "candidate_fingerprint": candidate_fingerprint,
        "promotion_performed": False, "stable_unchanged": True,
    }


def run(payload: object, context: object) -> dict[str, Any]:
    if not isinstance(payload, Mapping) or not isinstance(context, Mapping):
        return _result("rejected", "invalid_manifest_request")
    try:
        supplied_root = Path(payload["workspace_root"])
        if supplied_root.is_symlink():
            raise ValueError("workspace_invalid")
        root = supplied_root.resolve(strict=True)
        trusted_root = ROOT.resolve(strict=True)
        if (payload.get("workspace_id") != "rig-build" or supplied_root != root
                or not root.is_dir()
                or (root != trusted_root and (payload.get("candidate_mode") is not True
                    or (root / ".git").is_symlink() or not (root / ".git").is_file()))):
            raise ValueError("workspace_invalid")
        release_id = payload["release_id"]
        source_fingerprint = payload["source_fingerprint"]
        baseline_fingerprint = payload["stable_baseline_fingerprint"]
        if (not isinstance(release_id, str) or _RELEASE_ID.fullmatch(release_id) is None
                or not isinstance(source_fingerprint, str) or _HASH.fullmatch(source_fingerprint) is None
                or not isinstance(baseline_fingerprint, str) or _HASH.fullmatch(baseline_fingerprint) is None):
            raise ValueError("manifest_identity_invalid")
        test_refs = payload["test_evidence_refs"]
        migration_refs = payload["migration_refs"]
        if (not isinstance(test_refs, list) or not test_refs or len(test_refs) != len(set(test_refs))
                or not isinstance(migration_refs, list) or len(migration_refs) != len(set(migration_refs))):
            raise ValueError("manifest_references_invalid")
        evidence_refs = sorted(set([*test_refs, payload["gate_evidence_ref"]]))
        test_paths = [_safe_file(root, ref, evidence=True) for ref in test_refs]
        migration_paths = [_safe_file(root, ref, evidence=False) for ref in migration_refs]
        gate_path = _safe_file(root, payload["gate_evidence_ref"], evidence=True)
        if any(path is None for path in test_paths) or any(path is None for path in migration_paths) or gate_path is None:
            return _result("blocked", "candidate_evidence_unavailable", release_id)
        if any(not path.is_file() for path in test_paths + migration_paths) or not gate_path.is_file():
            return _result("blocked", "candidate_evidence_unavailable", release_id)
        if any(path.is_symlink() for path in test_paths + migration_paths + [gate_path]):
            raise ValueError("manifest_reference_invalid")
        scopes = context.get("_trusted_permission_scopes")
        permission_check = context.get("_trusted_permission_check")
        if not isinstance(scopes, Mapping) or not callable(permission_check):
            return _result("denied", "permission_context_unavailable", release_id)
        expected_output = f"rig-build/builds/{release_id}/evidence/candidate-manifest.json"
        if payload["output_path"] != expected_output:
            return _result("denied", "manifest_output_scope_invalid", release_id)
        output_path = root / expected_output
        filesystem_read_refs = sorted(set([*evidence_refs, *migration_refs]))
        from engine.runtime_paths import shared_state_root
        root_scope = {"workspace_root": str(root)} if root != trusted_root else {}
        expected_scopes = {
            "approval.read": {"resource": "approval_store", "path": str(shared_state_root(trusted_root) / "state/approvals.db"), "workspace_id": "rig-build", "action": "testing.execute"},
            "release.prepare": {"resource": "candidate_release_manifest", "workspace_id": "rig-build",
                                "release_id": release_id, "source_fingerprint": source_fingerprint,
                                "stable_baseline_fingerprint": baseline_fingerprint,
                                "output_path": expected_output, **root_scope},
            "filesystem.read": {"resource": "filesystem", "workspace_id": "rig-build",
                                 "paths": json.dumps(filesystem_read_refs, separators=(",", ":")), **root_scope},
            "filesystem.write": {"resource": "filesystem", "workspace_id": "rig-build", "path": expected_output, **root_scope},
            "evidence.read": {"resource": "evidence", "workspace_id": "rig-build",
                              "evidence_refs": json.dumps(evidence_refs, separators=(",", ":")), **root_scope},
            "evidence.write": {"resource": "evidence", "workspace_id": "rig-build", "evidence_ref": expected_output, **root_scope},
        }
        if any(scopes.get(permission) != expected for permission, expected in expected_scopes.items()):
            return _result("denied", "permission_scope_mismatch", release_id)
        # Recheck every applicable grant at the point of use. Dispatcher scopes
        # are exact paths and fingerprints derived from this same request.
        for permission in ("release.prepare", "filesystem.read", "filesystem.write", "evidence.read", "evidence.write", "approval.read"):
            scope = expected_scopes[permission]
            if not isinstance(scope, Mapping):
                return _result("denied", "permission_scope_missing", release_id)
            try:
                decision = permission_check(permission, scope)
            except Exception:
                decision = None
            if getattr(decision, "allowed", False) is not True:
                return _result("denied", "permission_denied", release_id)

        gate_bytes = gate_path.read_bytes()
        gate = json.loads(gate_bytes)
        if (not isinstance(gate, Mapping) or gate.get("status") != "passed"
                or gate.get("source_fingerprint") != source_fingerprint
                or gate.get("target_fingerprint") != baseline_fingerprint):
            return _result("blocked", "quality_gate_missing_or_stale", release_id)
        test_evidence_bytes = []
        for path in test_paths:
            test_bytes = path.read_bytes()
            test_evidence_bytes.append(test_bytes)
            test_evidence = json.loads(test_bytes)
            if root != trusted_root:
                from engine.evidence import source_fingerprint as current_fingerprint, validate_recorded_test_run
                if (test_evidence.get("actor") != "Noah" or validate_recorded_test_run(
                        test_evidence, repo_root=root, current_source_fingerprint=current_fingerprint(root)
                        ).get("status") != "eligible"):
                    return _result("blocked", "test_evidence_missing_or_stale", release_id)
            fingerprint = test_evidence.get("source_fingerprint") if isinstance(test_evidence, Mapping) else None
            result_record = test_evidence.get("result") if isinstance(test_evidence, Mapping) else None
            if (not isinstance(result_record, Mapping) or result_record.get("outcome") != "passed"
                    or not isinstance(fingerprint, Mapping) or fingerprint.get("digest") != source_fingerprint):
                return _result("blocked", "test_evidence_missing_or_stale", release_id)

        migration_bytes = [path.read_bytes() for path in migration_paths]
        evidence_fingerprints = {
            reference: hashlib.sha256(content).hexdigest()
            for reference, content in zip(test_refs, test_evidence_bytes, strict=True)
        }
        evidence_fingerprints[payload["gate_evidence_ref"]] = hashlib.sha256(gate_bytes).hexdigest()
        evidence_fingerprints.update({
            reference: hashlib.sha256(content).hexdigest()
            for reference, content in zip(migration_refs, migration_bytes, strict=True)
        })

        from engine.regression import assess_release_checkpoint
        assurance = (assess_release_checkpoint(root, checkpoint="build", release_id=release_id)
                     if root == trusted_root else assess_release_checkpoint(root, checkpoint="build", release_id=release_id,
                                                                            policy_root=trusted_root))
        if assurance["status"] != "passed" or assurance.get("source_fingerprint") != source_fingerprint:
            return _result("blocked", "integrated_regression_required", release_id)

        manifest = build_candidate_manifest(
            release_id=release_id,
            source_fingerprint=source_fingerprint,
            test_evidence_refs=sorted(test_refs),
            migration_refs=sorted(migration_refs),
            stable_baseline_fingerprint=baseline_fingerprint,
            approval_requirements=["release_promotion"],
            gate_evidence_ref=payload["gate_evidence_ref"],
            evidence_fingerprints=evidence_fingerprints,
        )
        content = (json.dumps(manifest, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode()
        output_path = _ensure_output_directory(root, expected_output)
        write_result = _write_immutable(output_path, content)
        if write_result == "manifest_conflict":
            return _result("blocked", write_result, release_id)
        if write_result not in {"manifest_prepared", "manifest_already_prepared"}:
            return _result("failed", write_result, release_id)
        return _result("prepared", write_result, release_id, expected_output,
                       manifest["candidate_fingerprint"])
    except (KeyError, OSError, RuntimeError, TypeError, ValueError, UnicodeError, json.JSONDecodeError):
        return _result("denied", "manifest_scope_or_input_invalid")

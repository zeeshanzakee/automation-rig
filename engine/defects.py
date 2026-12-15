"""Deterministic defect validation and backlog-derived register projection."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path, PurePosixPath
from typing import Any

from jsonschema import Draft202012Validator

from engine.backlog import BACKLOG_SCHEMA, flatten_items


_DEFECT_VALIDATOR = Draft202012Validator(BACKLOG_SCHEMA["$defs"]["defectRecord"])
_ENVIRONMENT_CODES = frozenset({"EPERM"})


def validate_defect_record(record: object) -> dict[str, Any]:
    """Return a structured result for a defect record from the backlog contract."""
    if not isinstance(record, Mapping):
        return {"status": "rejected", "issues": [{"code": "invalid_defect_record", "path": "defect_record"}]}
    errors = list(_DEFECT_VALIDATOR.iter_errors(record))
    issues: list[dict[str, str]] = []
    for error in sorted(errors, key=lambda item: (list(map(str, item.absolute_path)), item.validator or "")):
        path = "/".join(str(part) for part in error.absolute_path)
        issues.append({"code": "invalid_defect_record", "path": f"defect_record/{path}".rstrip("/"), "message": error.message})
    scope = record.get("scope")
    if isinstance(scope, list):
        for index, value in enumerate(scope):
            if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
                issues.append({"code": "invalid_defect_scope", "path": f"defect_record/scope/{index}"})
                continue
            path = PurePosixPath(value)
            if not path.parts or path.is_absolute() or any(part in {".", ".."} for part in path.parts) or path.as_posix() != value:
                issues.append({"code": "invalid_defect_scope", "path": f"defect_record/scope/{index}"})
    if issues:
        return {"status": "rejected", "issues": issues}
    return {"status": "accepted", "issues": []}


def classify_finding(finding: object) -> dict[str, Any]:
    """Keep permission/environment failures out of the product-defect register."""
    if not isinstance(finding, Mapping):
        return {"classification": "unclassified", "product_defect": False}
    codes = {
        finding.get(key)
        for key in ("code", "error_code", "reason_code")
        if isinstance(finding.get(key), str)
    }
    if finding.get("classification") == "environment_constraint" or codes & _ENVIRONMENT_CODES:
        return {"classification": "environment_constraint", "product_defect": False}
    if finding.get("classification") == "suspected_product_defect":
        return {"classification": "suspected_product_defect", "product_defect": False}
    return {"classification": "unclassified", "product_defect": False}


def _canonical_scope(record: Mapping[str, Any]) -> tuple[str, ...] | None:
    values = record.get("scope")
    if not isinstance(values, list) or not values:
        return None
    result: list[str] = []
    for value in values:
        if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
            return None
        path = PurePosixPath(value)
        if not path.parts or path.is_absolute() or any(part in {".", ".."} for part in path.parts) or path.as_posix() != value:
            return None
        result.append(path.as_posix())
    return tuple(sorted(set(result))) if len(set(result)) == len(result) else None


def _fingerprint(signature: str, scope: tuple[str, ...]) -> str:
    encoded = json.dumps(
        {"signature": signature.strip().casefold(), "scope": list(scope)},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _defect_approval_context(record: Mapping[str, Any]) -> tuple[str, dict[str, str]] | None:
    scope = _canonical_scope(record)
    signature = record.get("signature")
    if scope is None or not isinstance(signature, str) or not signature.strip():
        return None
    fingerprint = _fingerprint(signature, scope)
    resource = {
        "resource": "defect",
        "defect_fingerprint": fingerprint,
        "severity": str(record.get("severity", "")),
        "scope": json.dumps(list(scope), separators=(",", ":")),
    }
    return fingerprint, resource


def _timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _approval_matches(
    approval: object,
    *,
    approval_ref: str,
    principal: str,
    action: str,
    resource: Mapping[str, str],
    fingerprint: str,
    source_fingerprint: str,
    target_fingerprint: str,
    approval_kind: str,
    now: datetime,
) -> tuple[bool, str]:
    if not isinstance(approval, Mapping):
        return False, "approval_missing"
    if (approval.get("approval_ref") != approval_ref or approval.get("principal") != principal
            or approval.get("action") != action or approval.get("resource") != dict(resource)
            or approval.get("fingerprint") != fingerprint
            or approval.get("source_fingerprint") != source_fingerprint
            or approval.get("target_fingerprint") != target_fingerprint
            or approval.get("approval_kind") != approval_kind):
        return False, "approval_context_mismatch"
    if not isinstance(approval.get("approved_by"), str) or not approval.get("approved_by"):
        return False, "approval_invalid"
    if approval.get("approved_by") == principal:
        return False, "self_approval"
    expires_at = _timestamp(approval.get("expires_at"))
    if expires_at is None:
        return False, "approval_invalid"
    if now >= expires_at:
        return False, "approval_expired"
    return True, "approval_valid"


def evaluate_defect_disposition(
    record: object,
    *,
    approval_store: Any,
    principal: str | None = None,
    now: datetime | None = None,
    release_requested: bool = False,
    release_approval_ref: str | None = None,
    release_principal: str | None = None,
    release_fingerprint: str | None = None,
) -> dict[str, Any]:
    """Evaluate a defect's work disposition without mutating or promoting it."""
    validation = validate_defect_record(record)
    if validation["status"] != "accepted" or not isinstance(record, Mapping):
        return {"status": "rejected", "reason_code": "invalid_defect_record", "disposition": None}
    severity = record["severity"]
    disposition = record["disposition"]
    instant = now or datetime.now(timezone.utc)
    if instant.tzinfo is None:
        return {"status": "rejected", "reason_code": "evaluation_time_invalid", "disposition": disposition}
    # S1 is explicitly non-waivable. No risk acceptance can override this.
    if severity == "S1":
        return {"status": "blocked", "reason_code": "nonwaivable_severity", "disposition": disposition}

    risk = record.get("risk_acceptance")
    if disposition == "deferred":
        if severity != "S4" or not isinstance(risk, Mapping):
            return {"status": "blocked", "reason_code": "risk_acceptance_required", "disposition": disposition}
        context = _defect_approval_context(record)
        if context is None:
            return {"status": "blocked", "reason_code": "risk_acceptance_scope_invalid", "disposition": disposition}
        fingerprint, resource = context
        if not isinstance(principal, str) or not principal:
            return {"status": "blocked", "reason_code": "risk_acceptance_principal_required", "disposition": disposition}
        accepted_until = _timestamp(risk.get("expires_at"))
        if accepted_until is None or instant >= accepted_until:
            return {"status": "blocked", "reason_code": "risk_acceptance_expired", "disposition": disposition}
        try:
            approval = approval_store.lookup(risk.get("approval_ref"))
        except Exception:
            approval = None
        accepted, reason = _approval_matches(
            approval, approval_ref=risk["approval_ref"], principal=principal,
            action="risk_acceptance", resource=resource, fingerprint=fingerprint,
            source_fingerprint=fingerprint, target_fingerprint=fingerprint,
            approval_kind="risk_acceptance", now=instant,
        )
        if not accepted or not isinstance(approval, Mapping):
            return {"status": "blocked", "reason_code": reason, "disposition": disposition}
        approved_until = _timestamp(approval.get("expires_at"))
        if (approval.get("approved_by") != risk.get("accepted_by")
                or approval.get("rationale") != risk.get("rationale")
                or approved_until != accepted_until):
            return {"status": "blocked", "reason_code": "risk_acceptance_context_mismatch", "disposition": disposition}
        result = {"status": "deferred", "reason_code": "risk_acceptance_valid", "disposition": "deferred",
                  "work_status": "open", "approval_ref": risk["approval_ref"], "review_trigger": risk["review_trigger"]}
    else:
        if risk is not None:
            return {"status": "blocked", "reason_code": "risk_acceptance_without_deferral", "disposition": disposition}
        result = {"status": "open", "reason_code": "no_risk_deferral", "disposition": disposition,
                  "work_status": "open"}

    if not release_requested:
        return result
    if (not isinstance(release_approval_ref, str) or not release_approval_ref
            or not isinstance(release_principal, str) or not release_principal
            or not isinstance(release_fingerprint, str) or not release_fingerprint):
        return {"status": "denied", "reason_code": "release_approval_required", "disposition": disposition}
    try:
        release_approval = approval_store.lookup(release_approval_ref)
    except Exception:
        release_approval = None
    defect_context = _defect_approval_context(record)
    if defect_context is None:
        return {"status": "denied", "reason_code": "release_scope_invalid", "disposition": disposition}
    release_scope = {"resource": "defect_release", "defect_fingerprint": defect_context[0],
                     "release_fingerprint": release_fingerprint}
    approved, reason = _approval_matches(
        release_approval, approval_ref=release_approval_ref, principal=release_principal,
        action="release.prepare", resource=release_scope, fingerprint=release_fingerprint,
        source_fingerprint=defect_context[0], target_fingerprint=release_fingerprint,
        approval_kind="release_promotion", now=instant,
    )
    if not approved:
        return {"status": "denied", "reason_code": reason, "disposition": disposition}
    return {"status": "approved", "reason_code": "release_approval_validated", "disposition": disposition,
            "work_status": result.get("work_status", "open"), "release_approval_ref": release_approval_ref}


def derive_defect_register(backlog: object) -> dict[str, Any]:
    """Project defect items from the authoritative backlog and merge duplicate evidence.

    This function is read-only. The backlog remains the only persistent defect
    store; this result groups items with the same normalized signature and
    exact canonical scope.
    """
    if not isinstance(backlog, Mapping) or not isinstance(backlog.get("items"), list):
        return {"status": "rejected", "items": [], "issues": [{"code": "invalid_backlog", "path": "items"}]}
    groups: dict[str, list[tuple[Mapping[str, Any], Mapping[str, Any], tuple[str, ...]]]] = {}
    issues: list[dict[str, str]] = []
    for item in flatten_items(dict(backlog)):
        if item.get("classification") != "defect":
            continue
        record = item.get("defect_record")
        validation = validate_defect_record(record)
        if validation["status"] != "accepted":
            for issue in validation["issues"]:
                issues.append({**issue, "item_id": str(item.get("id", ""))})
            continue
        assert isinstance(record, Mapping)
        scope = _canonical_scope(record)
        if scope is None:
            issues.append({"code": "invalid_defect_scope", "path": "defect_record/scope", "item_id": str(item.get("id", ""))})
            continue
        signature = record["signature"].strip()
        if not signature:
            issues.append({"code": "invalid_defect_signature", "path": "defect_record/signature", "item_id": str(item.get("id", ""))})
            continue
        fingerprint = _fingerprint(signature, scope)
        groups.setdefault(fingerprint, []).append((item, record, scope))
    if issues:
        return {"status": "rejected", "items": [], "issues": sorted(issues, key=lambda issue: (issue.get("item_id", ""), issue["path"], issue["code"]))}

    projected: list[dict[str, Any]] = []
    for fingerprint, entries in sorted(groups.items()):
        entries.sort(key=lambda entry: str(entry[0].get("id", "")))
        first_item, first_record, scope = entries[0]
        stable_fields = ("severity", "priority", "affected_refs", "disposition")
        for item, record, _ in entries[1:]:
            if any(record.get(field) != first_record.get(field) for field in stable_fields):
                return {
                    "status": "rejected", "items": [],
                    "issues": [{"code": "duplicate_defect_metadata_conflict", "path": "defect_record", "item_id": str(item.get("id", ""))}],
                }
        evidence_refs = sorted({
            evidence
            for _, record, _ in entries
            for evidence in record["evidence_refs"]
        })
        projected.append({
            "id": str(first_item.get("id", "")),
            "source_item_ids": sorted(str(item.get("id", "")) for item, _, _ in entries),
            "signature": first_record["signature"].strip(),
            "fingerprint": fingerprint,
            "scope": list(scope),
            "severity": first_record["severity"],
            "priority": first_record["priority"],
            "affected_refs": sorted(first_record["affected_refs"]),
            "evidence_refs": evidence_refs,
            "disposition": first_record["disposition"],
        })
    return {"status": "ready", "items": projected, "issues": []}


def evaluate_defect_retest(
    record: object, request: object, *, repo_root: Path, context: object,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Propose closure or reopening from an authenticated matching actual retest.

    The caller must persist the proposal through the authoritative backlog's CAS
    and lifecycle controls. This evaluator neither writes records nor grants a
    release, risk exception or operational permission.
    """
    from copy import deepcopy
    from engine.evidence import source_fingerprint, validate_recorded_test_run
    from engine.quality import evaluate_quality_gate
    from tools.quality.evaluate_rules import _read_evidence, _authenticated_assessment

    disposition = record.get('disposition') if isinstance(record, Mapping) else None
    def blocked(reason):
        return {'status': 'blocked', 'reason_code': reason, 'disposition': disposition}
    if validate_defect_record(record)['status'] != 'accepted':
        return blocked('invalid_defect_record')
    if not isinstance(request, Mapping):
        return blocked('matching_retest_required')
    evaluation = evaluate_quality_gate(request)
    if evaluation['status'] not in {'passed', 'failed'} or request.get('exceptions'):
        return blocked('retest_quality_invalid')
    instant = now or datetime.now(timezone.utc)
    if instant.tzinfo is None:
        return blocked('evaluation_time_invalid')
    defect_context = _defect_approval_context(record)
    if defect_context is None:
        return blocked('invalid_defect_record')
    identity = json.dumps({'defect_fingerprint': defect_context[0],
                           'affected_refs': sorted(record['affected_refs'])}, sort_keys=True)
    checks = request['checks']
    if (request['task_id'] not in record['affected_refs'] or not any(
            c['check_id'] == 'defect_identity' and c['mandatory'] is True
            and c['status'] == 'passed' and c['summary'] == identity for c in checks)):
        return blocked('retest_defect_identity_mismatch')
    try:
        root = Path(repo_root).resolve(strict=True)
        source = source_fingerprint(root)
        if source['digest'] != request['current_source_fingerprint']:
            return blocked('retest_source_mismatch')
        refs = sorted({c['evidence_ref'] for c in checks})
        records = {r: _read_evidence(root, r, request['task_id']) for r in refs}
        if any(v is None for v in records.values()):
            return blocked('retest_evidence_missing')
        artifacts = {r: (root / r).read_bytes() for r in refs}
        if any(json.loads(artifacts[r]) != records[r] for r in refs):
            return blocked('retest_evidence_changed')
        if _authenticated_assessment(root, request, context, artifacts) is None:
            return blocked('retest_assessment_not_authenticated')
        outcomes = []
        test_refs = sorted({c['evidence_ref'] for c in checks if c['mandatory'] and c['category'] == 'tests'})
        for ref in test_refs:
            evidence = records[ref]
            validation = validate_recorded_test_run(dict(evidence), repo_root=root,
                                                    current_source_fingerprint=source)
            if validation['status'] not in {'eligible', 'failed'} or evidence['result']['skipped_count']:
                return blocked('matching_actual_retest_required')
            expected = 'passed' if validation['status'] == 'eligible' else 'failed'
            if any(c['status'] != expected for c in checks
                   if c['mandatory'] and c['category'] == 'tests' and c['evidence_ref'] == ref):
                return blocked('retest_outcome_mismatch')
            outcomes.append(validation['status'])
        if not outcomes:
            return blocked('matching_actual_retest_required')
        if 'failed' not in outcomes and evaluation['status'] != 'passed':
            return blocked('retest_quality_failed')
        if (source_fingerprint(root) != source
                or any((root / r).read_bytes() != artifacts[r] for r in refs)):
            return blocked('retest_evidence_changed')
        failed = 'failed' in outcomes
        proposed = deepcopy(dict(record))
        proposed['disposition'] = 'open' if failed else 'closed'
        # A completed remediation must not retain a deferred-risk assertion.
        proposed['risk_acceptance'] = None
        proposed['evidence_refs'] = sorted(set(proposed['evidence_refs']) | set(test_refs))
        proposed['history'].append({'at': instant.isoformat(),
            'action': 'reopened' if failed else 'verified_closed',
            'note': 'Authenticated independent assessment and matching actual current-source retest',
            'evidence_ref': test_refs[0]})
        return {'status': 'reopened' if failed else 'verified_closed',
                'reason_code': 'matching_retest_failed' if failed else 'matching_retest_passed',
                'disposition': proposed['disposition'], 'proposed_record': proposed,
                'persisted': False}
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError):
        return blocked('retest_evidence_invalid')


def apply_defect_retest(
    workspace_root: Path, defect_id: str, request: object, *, expected_revision: str,
    repo_root: Path, context: object,
) -> dict[str, Any]:
    """CAS-persist a retest disposition from an already authorized engine caller.

    Like update_task_status, the caller owns capability authorization. No tool is
    registered or activated by this API. Closure does not bypass the separate
    task lifecycle acceptance gate; a failed retest reactivates verified work.
    """
    from engine.backlog import (_backlog_lock, _atomic_write, _revision,
                                validate_backlog, _LEAF_TRANSITIONS)
    try:
        supplied = Path(workspace_root)
        if supplied.is_symlink():
            return {'status': 'blocked', 'reason_code': 'workspace_symlink'}
        workspace = supplied.resolve(strict=True)
        root = Path(repo_root).resolve(strict=True)
        workspace.relative_to(root)
        path, state = workspace / 'backlog.json', workspace / '.rig'
        if path.is_symlink() or state.is_symlink() or not path.is_file():
            return {'status': 'blocked', 'reason_code': 'backlog_unavailable'}
        state.mkdir(exist_ok=True)
        with _backlog_lock(state / 'backlog.lock'):
            before = path.read_bytes()
            if expected_revision != _revision(before):
                return {'status': 'blocked', 'reason_code': 'revision_conflict'}
            backlog = json.loads(before)
            if validate_backlog(backlog):
                return {'status': 'blocked', 'reason_code': 'invalid_current_backlog'}
            items = {i['id']: i for i in flatten_items(backlog)}
            item = items.get(defect_id)
            if (not item or item.get('classification') != 'defect' or item.get('subtasks')):
                return {'status': 'blocked', 'reason_code': 'defect_leaf_required'}
            result = evaluate_defect_retest(item.get('defect_record'), request,
                                           repo_root=root, context=context)
            if result['status'] not in {'verified_closed', 'reopened'}:
                return result
            item['defect_record'] = result['proposed_record']
            if result['status'] == 'reopened' and item['status'] == 'verified':
                assert 'active' in _LEAF_TRANSITIONS['verified']
                item['status'] = 'active'
            if validate_backlog(backlog):
                return {'status': 'blocked', 'reason_code': 'invalid_update'}
            # Lock-honouring writers cannot race this transaction. Also reject a
            # manual edit that bypassed the lock while retest validation ran.
            if path.read_bytes() != before:
                return {'status': 'blocked', 'reason_code': 'revision_conflict'}
            content = (json.dumps(backlog, indent=2) + '\n').encode()
            _atomic_write(path, content)
            return {**result, 'persisted': True, 'revision': _revision(content),
                    'task_status': item['status']}
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
        return {'status': 'blocked', 'reason_code': 'defect_retest_update_unavailable'}

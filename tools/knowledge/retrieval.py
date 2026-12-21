"""Registered scoped catalogue reads; no vector/network authority."""
import json

from engine.knowledge.indexer import Source
from engine.knowledge.retriever import retrieve
from engine.permissions import PermissionDecision
from engine.vector import VectorAccessContext
from tools.filesystem import common as fs


def permission_scopes(payload, permissions):
    try:
        root, target = fs.safe_target(payload)
        if target.relative_to(root).parts[0] != "knowledge" or target.suffix != ".json":
            return None
        return {"filesystem.read": {"resource": "filesystem", "path": str(target)},
                "knowledge.read": {"resource": "knowledge", "path": str(target),
                                   "project_id": payload["scope"]}}
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return None


def search(payload, context):
    try:
        scopes = permission_scopes(payload, None)
        if scopes is None or context.get("_trusted_permission_scopes") != scopes:
            raise ValueError("scope")
        check = context.get("_trusted_permission_check")
        decision = check("knowledge.read", scopes["knowledge.read"])
        if not isinstance(decision, PermissionDecision) or not decision.allowed or decision.reason_code != "allowed":
            raise ValueError("denied")
        _, target = fs._authorize(payload, context, ["filesystem.read"])
        catalogue = json.loads(fs._read(target))
        if not isinstance(catalogue, dict) or set(catalogue) != {"items"} or not isinstance(catalogue["items"], list):
            raise ValueError("catalogue")
        records = [Source(**row) for row in catalogue["items"]]
        return retrieve(payload["scope"], records, access_context=VectorAccessContext(payload["scope"]),
                        source_id=payload.get("source_id"), query=payload.get("query"),
                        source_ref=payload.get("source_ref"), limit=payload.get("limit", 10))
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return {"status": "rejected", "reason": "knowledge_policy_or_retrieval_failed"}


def get(payload, context):
    return search(payload, context)

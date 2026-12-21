"""Exact/structured first retrieval from authoritative scoped records.

Vector hits are hints only. Callers must already hold the relevant authority;
the registered catalogue tools never request semantic fallback.
"""
from __future__ import annotations

import hashlib
import re

from engine import vector
from engine.knowledge.indexer import Source
from engine.publish_preflight import SECRET
from engine.permissions import PermissionDecision

_MAX_RECORDS = 1000
_MAX_BYTES = 1024 * 1024


def _tokens(text):
    return set(re.findall(r"[\w]+", text.casefold()))


def retrieve(scope, sources, *, access_context, source_id=None, query=None,
             source_ref=None, limit=10, allow_semantic=False, semantic_permission_check=None, semantic_backend=None):
    """Return current authorised sources with retrieval mode; no fabricated hits.

    The source manifest and access context are trusted host inputs. Setting
    allow_semantic requires a separately authorised and configured backend (the
    existing vector.search interface) supplied by that host;
    it is not exposed by a registered skill payload.
    """
    vector._authorize_scope(scope, access_context)
    if (not isinstance(sources, (list, tuple)) or len(sources) > _MAX_RECORDS
            or type(limit) is not int or not 1 <= limit <= 50
            or type(allow_semantic) is not bool
            or any(v is not None and (not isinstance(v, str) or not v.strip()
                   or len(v) > 4096 or SECRET.search(v.encode()))
                   for v in (source_id, query, source_ref))
            or not any(v is not None for v in (source_id, query, source_ref))):
        raise ValueError("retrieval_input_invalid")
    available = {}
    total = 0
    for row in sources:
        if not isinstance(row, Source):
            raise ValueError("source_record_invalid")
        if row.scope != scope:
            continue
        if any(not isinstance(v, str) or not v.strip() for v in
               (row.source_id, row.source_ref, row.text)):
            raise ValueError("source_record_invalid")
        raw = row.text.encode()
        total += len(raw) + len(row.source_ref.encode()) + len(row.source_id.encode())
        if total > _MAX_BYTES or row.source_id in available:
            raise ValueError("source_manifest_invalid")
        if any(SECRET.search(v.encode()) for v in (row.source_id, row.source_ref, row.text)):
            raise ValueError("source_sensitive")
        available[row.source_id] = row
    eligible = {k: r for k, r in available.items() if source_ref is None or r.source_ref == source_ref}

    def result(mode, rows):
        return {"status": "ok", "mode": mode, "scope": scope, "matches": [
            {"source_id": r.source_id, "source_ref": r.source_ref, "scope": r.scope,
             "source_hash": hashlib.sha256(r.text.encode()).hexdigest(), "text": r.text}
            for r in rows[:limit]]}

    if source_id in eligible:
        return result("exact", [eligible[source_id]])
    if query is None:
        return result("structured" if source_id is None else "none",
                      [eligible[k] for k in sorted(eligible)] if source_id is None else [])
    tokens = _tokens(query)
    matches = [r for _, r in sorted(eligible.items()) if tokens and
               tokens <= _tokens(r.text + " " + r.source_id + " " + r.source_ref)]
    if matches:
        return result("keyword", matches)
    if not allow_semantic or not eligible:
        return result("none", [])
    # The existing vector subsystem enforces collection isolation. Validate
    # returned metadata against the current authoritative manifest, not vector text.
    if not callable(semantic_permission_check) or not callable(semantic_backend):
        raise PermissionError("semantic_permission_required")
    decision = semantic_permission_check("vector.read", {"resource": "vector_collection", "scope": scope})
    if not isinstance(decision, PermissionDecision) or not decision.allowed or decision.reason_code != "allowed":
        raise PermissionError("semantic_permission_denied")
    response = semantic_backend(scope, query, access_context=access_context)
    if not isinstance(response, dict):
        raise ValueError("vector_response_invalid")
    ids, metadata = response.get("ids"), response.get("metadatas")
    if (not isinstance(ids, list) or len(ids) != 1 or not isinstance(ids[0], list)
            or not isinstance(metadata, list) or len(metadata) != 1
            or not isinstance(metadata[0], list) or len(ids[0]) != len(metadata[0])
            or len(ids[0]) > 50):
        raise ValueError("vector_response_invalid")
    seen = set()
    hits = []
    for key, fields in zip(ids[0], metadata[0]):
        if not isinstance(key, str) or key in seen or not isinstance(fields, dict):
            raise ValueError("vector_response_invalid")
        seen.add(key)
        row = eligible.get(key)
        if (row is not None and fields.get("scope") == scope
                and fields.get("source_id") == key
                and fields.get("source_ref") == row.source_ref
                and fields.get("source_hash") == hashlib.sha256(row.text.encode()).hexdigest()):
            hits.append(row)
    return result("semantic" if hits else "none", hits)

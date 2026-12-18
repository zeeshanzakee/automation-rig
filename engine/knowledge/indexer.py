"""RIG-0002.5: synchronise a complete, authoritative scoped source manifest."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Any

from engine import vector


@dataclass(frozen=True)
class Source:
    source_id: str
    scope: str
    source_ref: str
    text: str


class IndexSyncError(RuntimeError):
    """A failed synchronisation may be retried from the authoritative manifest."""

    def __init__(self, reason_code: str, **details: Any):
        super().__init__(reason_code)
        self.reason_code = reason_code
        self.details = details


def _manifest(scope: str, sources: list[Source] | tuple[Source, ...]) -> dict[str, Source]:
    if not isinstance(sources, (list, tuple)):
        raise IndexSyncError('invalid_source_manifest')
    records = {}
    for source in sources:
        if not isinstance(source, Source) or any(
            not isinstance(value, str) or not value.strip()
            for value in (source.source_id, source.scope, source.source_ref, source.text)
        ):
            raise IndexSyncError('invalid_source_record')
        if source.scope != scope:
            raise IndexSyncError('source_scope_mismatch')
        if source.source_id in records:
            raise IndexSyncError('duplicate_source_id')
        records[source.source_id] = source
    return records


def _snapshot(target: Any, scope: str) -> dict[str, dict[str, Any]]:
    result = target.get(include=['metadatas'])
    if not isinstance(result, dict):
        raise IndexSyncError('invalid_index_snapshot')
    ids, metadata = result.get('ids'), result.get('metadatas')
    if not isinstance(ids, list) or not isinstance(metadata, list) or len(ids) != len(metadata):
        raise IndexSyncError('invalid_index_snapshot')
    records = {}
    for source_id, fields in zip(ids, metadata):
        if (not isinstance(source_id, str) or not source_id.strip() or source_id in records
                or not isinstance(fields, dict) or fields.get('scope') != scope):
            raise IndexSyncError('invalid_or_unscoped_index_record')
        records[source_id] = fields
    return records


def sync_index(
    scope: str,
    sources: list[Source] | tuple[Source, ...],
    *,
    access_context: vector.VectorAccessContext,
    rebuild: bool = False,
) -> dict[str, Any]:
    """Reconcile one complete scope. An empty manifest removes all its records.

    Callers must supply a trusted access context and serialize writers per scope.
    Rebuild regenerates every embedding and verifies the persisted manifest.
    """
    try:
        vector._authorize_scope(scope, access_context)
    except PermissionError as exc:
        raise IndexSyncError('scope_access_denied') from exc
    except ValueError as exc:
        raise IndexSyncError('invalid_scope') from exc
    if type(rebuild) is not bool:
        raise IndexSyncError('invalid_rebuild_flag')
    manifest = _manifest(scope, sources)
    stage = 'embedding_config'
    try:
        config = vector._read_embedding_config()
        identity = vector._embedding_identity(config)
        stage = 'collection'
        target = vector.collection(scope, access_context=access_context, embedding_identity=identity)
        stage = 'snapshot'
        existing = _snapshot(target, scope)
        expected = {}
        upserted = []
        refreshed = []
        unchanged = []
        for source_id in sorted(manifest):
            source = manifest[source_id]
            fields = {
                'source_id': source_id,
                'source_hash': hashlib.sha256(source.text.encode('utf-8')).hexdigest(),
                'scope': scope,
                'source_ref': source.source_ref,
                **identity,
            }
            expected[source_id] = fields
            previous = existing.get(source_id, {})
            if not rebuild and all(previous.get(key) == value for key, value in fields.items()
                                   if key != 'source_ref'):
                if previous.get('source_ref') != source.source_ref:
                    stage = 'metadata_update'
                    target.update(ids=[source_id], metadatas=[fields])
                    refreshed.append(source_id)
                else:
                    unchanged.append(source_id)
                continue
            stage = 'embedding'
            embedding, actual_identity = vector._embedding(config, source.text)
            if actual_identity != identity:
                raise IndexSyncError('embedding_identity_changed')
            stage = 'upsert'
            target.upsert(ids=[source_id], documents=[source.text], embeddings=[embedding],
                          metadatas=[fields])
            upserted.append(source_id)

        deleted = sorted(existing.keys() - manifest.keys())
        if deleted:
            stage = 'delete'
            target.delete(ids=deleted, where={'scope': scope})
        stage = 'verification'
        actual = _snapshot(target, scope)
        missing = sorted(expected.keys() - actual.keys())
        unexpected = sorted(actual.keys() - expected.keys())
        mismatched = sorted(
            source_id for source_id in expected.keys() & actual.keys()
            if any(actual[source_id].get(key) != value for key, value in expected[source_id].items())
        )
        if missing or unexpected or mismatched:
            raise IndexSyncError('index_manifest_mismatch', missing=missing,
                                 unexpected=unexpected, mismatched=mismatched)
    except IndexSyncError:
        raise
    except vector.EmbeddingRejected as exc:
        raise IndexSyncError('embedding_rejected', stage=stage) from exc
    except vector.EmbeddingUnavailable as exc:
        raise IndexSyncError('embedding_unavailable', stage=stage) from exc
    except Exception as exc:
        # Backend exception types vary. Keep source text and provider details out of reports.
        raise IndexSyncError('index_sync_failed', stage=stage) from exc
    return {'status': 'verified', 'scope': scope, 'ids': sorted(actual),
            'upserted': upserted, 'metadata_updated': refreshed,
            'unchanged': unchanged, 'deleted': deleted}


def rebuild_index(scope: str, sources: list[Source] | tuple[Source, ...], *,
                  access_context: vector.VectorAccessContext) -> dict[str, Any]:
    return sync_index(scope, sources, access_context=access_context, rebuild=True)

"""TST-RIG-0002.5: deterministic scoped index contract tests."""

import hashlib
from types import SimpleNamespace

import pytest

from engine import vector
from engine.knowledge.indexer import IndexSyncError, Source, rebuild_index, sync_index


class MemoryCollection:
    def __init__(self, metadata):
        self.metadata = metadata
        self.records = {}
        self.upserts = []
        self.deletes = []

    def get(self, *, include):
        assert set(include) <= {'metadatas', 'documents', 'embeddings'}
        result = {'ids': list(self.records)}
        if 'metadatas' in include:
            result['metadatas'] = [dict(row['metadata']) for row in self.records.values()]
        if 'documents' in include:
            result['documents'] = [row['document'] for row in self.records.values()]
        if 'embeddings' in include:
            result['embeddings'] = [row['embedding'] for row in self.records.values()]
        return result

    def upsert(self, *, ids, documents, embeddings, metadatas):
        assert len(ids) == len(documents) == len(embeddings) == len(metadatas) == 1
        self.upserts.extend(ids)
        self.records[ids[0]] = {'document': documents[0], 'embedding': embeddings[0],
                                'metadata': dict(metadatas[0])}

    def update(self, *, ids, metadatas):
        self.records[ids[0]]['metadata'].update(metadatas[0])

    def delete(self, *, ids, where):
        self.deletes.append((list(ids), dict(where)))
        for key in ids:
            if self.records[key]['metadata']['scope'] == where['scope']:
                del self.records[key]


@pytest.fixture
def rig(monkeypatch):
    collections = {}
    calls = []
    identity = {'model_id': 'local', 'model_version': '1',
                'model_fingerprint': 'a' * 64, 'dimension': 2}

    def get_or_create_collection(name, metadata):
        return collections.setdefault(name, MemoryCollection(metadata))

    def encode(texts):
        calls.extend(texts)
        return [[float(len(text)), 1.0] for text in texts]

    client = SimpleNamespace(get_or_create_collection=get_or_create_collection)
    monkeypatch.setattr(vector, 'client', lambda: client)
    monkeypatch.setattr(vector, '_read_embedding_config', lambda: {})
    monkeypatch.setattr(vector, '_embedding_identity', lambda config: dict(identity))
    monkeypatch.setattr(vector, '_load_local_embedder', lambda config: encode)
    return SimpleNamespace(collections=collections, calls=calls, identity=identity,
                           access=vector.VectorAccessContext('alpha'))


def source(key='one', text='original', scope='alpha', ref='notes/one.md'):
    return Source(key, scope, ref, text)


def test_unchanged_hash_does_not_embed(rig):
    sync_index('alpha', [source()], access_context=rig.access)
    target = rig.collections['project_alpha']
    rig.calls.clear()
    target.upserts.clear()
    result = sync_index('alpha', [source()], access_context=rig.access)
    assert result['unchanged'] == ['one']
    assert rig.calls == target.upserts == []
    assert target.deletes == []
    assert target.records['one']['metadata'] == {
        'source_id': 'one', 'scope': 'alpha', 'source_ref': 'notes/one.md',
        'source_hash': hashlib.sha256(b'original').hexdigest(), **rig.identity,
    }


def test_changed_source_updates_once(rig):
    second = source('two', 'stable', ref='notes/two.md')
    sync_index('alpha', [source(), second], access_context=rig.access)
    target = rig.collections['project_alpha']
    rig.calls.clear()
    target.upserts.clear()
    changed = source(text='revised content')
    result = sync_index('alpha', [second, changed], access_context=rig.access)
    assert result['upserted'] == target.upserts == ['one']
    assert result['unchanged'] == ['two']
    assert rig.calls == ['revised content']
    row = target.records['one']
    assert row['document'] == changed.text
    assert row['metadata']['source_hash'] == hashlib.sha256(changed.text.encode()).hexdigest()
    assert row['metadata']['source_ref'] == changed.source_ref
    sync_index('alpha', [changed, second], access_context=rig.access)
    assert rig.calls == ['revised content']


def test_deleted_source_removes_only_scoped_records(rig):
    other = vector.VectorAccessContext('beta')
    sync_index('beta', [source(scope='beta')], access_context=other)
    keep = source('keep', 'retained')
    sync_index('alpha', [source(), keep], access_context=rig.access)
    rig.calls.clear()
    result = sync_index('alpha', [keep], access_context=rig.access)
    alpha = rig.collections['project_alpha']
    beta = rig.collections['project_beta']
    assert result['deleted'] == ['one']
    assert alpha.deletes == [(['one'], {'scope': 'alpha'})]
    assert set(alpha.records) == {'keep'}
    assert set(beta.records) == {'one'}
    assert beta.deletes == rig.calls == []
    assert sync_index('alpha', [], access_context=rig.access)['ids'] == []
    assert set(beta.records) == {'one'}


def test_rebuild_matches_authoritative_manifest(rig):
    sync_index('alpha', [source(), source('stale')], access_context=rig.access)
    target = rig.collections['project_alpha']
    target.records['one']['embedding'] = [0.0, 0.0]
    target.records['one']['document'] = 'corrupted'
    rig.calls.clear()
    manifest = [source('two', 'new', ref='notes/two.md'), source()]
    result = rebuild_index('alpha', manifest, access_context=rig.access)
    assert result['status'] == 'verified'
    assert result['ids'] == sorted(item.source_id for item in manifest)
    assert result['deleted'] == ['stale']
    assert result['upserted'] == ['one', 'two']
    assert rig.calls == ['original', 'new']
    assert target.records['one']['embedding'] == [8.0, 1.0]
    assert target.records['one']['document'] == 'original'
    assert {key: row['metadata']['source_ref'] for key, row in target.records.items()} == {
        item.source_id: item.source_ref for item in manifest}


def test_rebuild_detects_silent_write_failure(rig, monkeypatch):
    sync_index('alpha', [], access_context=rig.access)
    target = rig.collections['project_alpha']
    monkeypatch.setattr(target, 'upsert', lambda **kwargs: None)
    with pytest.raises(IndexSyncError) as failure:
        rebuild_index('alpha', [source()], access_context=rig.access)
    assert failure.value.reason_code == 'index_manifest_mismatch'
    assert failure.value.details['missing'] == ['one']


@pytest.mark.parametrize('field, corrupted', [
    ('document', 'corrupted'),
    ('embedding', [0.0, 0.0]),
])
def test_rebuild_rejects_dropped_upsert_with_matching_metadata(rig, monkeypatch, field, corrupted):
    """RIG-0002.8: persisted IDs and metadata alone cannot prove a rebuild."""
    sync_index('alpha', [source()], access_context=rig.access)
    target = rig.collections['project_alpha']
    row = target.records['one']
    metadata = dict(row['metadata'])
    row[field] = corrupted
    attempted = []
    monkeypatch.setattr(target, 'upsert', lambda **kwargs: attempted.extend(kwargs['ids']))
    rig.calls.clear()
    with pytest.raises(IndexSyncError) as failure:
        rebuild_index('alpha', [source()], access_context=rig.access)
    assert attempted == ['one']
    assert rig.calls == ['original']
    assert row['metadata'] == metadata
    assert failure.value.reason_code == 'index_manifest_mismatch'
    assert failure.value.details == {'missing': [], 'unexpected': [], 'mismatched': ['one']}


@pytest.mark.parametrize('field, value', [
    ('documents', None), ('documents', []), ('documents', [None]),
    ('documents', ['wrong']), ('documents', [b'original']),
    ('embeddings', None), ('embeddings', []), ('embeddings', [None]),
    ('embeddings', [[8.0]]), ('embeddings', [[8.0, 1.0, 0.0]]),
    ('embeddings', [[8.0, float('nan')]]),
    ('embeddings', [[float('inf'), 1.0]]),
    ('embeddings', [[8.0, True]]), ('embeddings', [[8.0, '1.0']]),
    ('embeddings', [[8.01, 1.0]]),
])
def test_rejects_invalid_persisted_content(rig, monkeypatch, field, value):
    sync_index('alpha', [], access_context=rig.access)
    target = rig.collections['project_alpha']
    read = target.get

    def faulty_read(*, include):
        result = read(include=include)
        if field in include:
            result[field] = value
        return result

    monkeypatch.setattr(target, 'get', faulty_read)
    with pytest.raises(IndexSyncError) as failure:
        sync_index('alpha', [source()], access_context=rig.access)
    assert failure.value.reason_code == 'index_manifest_mismatch'
    assert failure.value.details['mismatched'] == ['one']


def test_verification_read_error_is_structured(rig, monkeypatch):
    sync_index('alpha', [source()], access_context=rig.access)
    target = rig.collections['project_alpha']
    read = target.get

    def unavailable(*, include):
        if 'documents' in include:
            raise OSError('private backend details')
        return read(include=include)

    monkeypatch.setattr(target, 'get', unavailable)
    with pytest.raises(IndexSyncError) as failure:
        rebuild_index('alpha', [source()], access_context=rig.access)
    assert failure.value.reason_code == 'index_sync_failed'
    assert failure.value.details == {'stage': 'verification'}


def test_array_readback_allows_rounding_and_reordered_ids(rig, monkeypatch):
    sync_index('alpha', [], access_context=rig.access)
    target = rig.collections['project_alpha']
    read = target.get

    class Array:
        def __init__(self, values):
            self.values = values

        def tolist(self):
            return self.values

        def __bool__(self):
            raise ValueError('ambiguous array truth value')

    def array_read(*, include):
        result = read(include=include)
        if 'embeddings' in include:
            for values in result.values():
                values.reverse()
            result['embeddings'] = Array([[x + 1e-7, y] for x, y in result['embeddings']])
        return result

    monkeypatch.setattr(target, 'get', array_read)
    result = rebuild_index('alpha', [source(), source('two', 'new')], access_context=rig.access)
    assert result['status'] == 'verified'
    assert result['ids'] == ['one', 'two']


def test_unchanged_corrupt_document_fails_without_embedding(rig):
    sync_index('alpha', [source()], access_context=rig.access)
    target = rig.collections['project_alpha']
    target.records['one']['document'] = 'wrong'
    rig.calls.clear()
    with pytest.raises(IndexSyncError) as failure:
        sync_index('alpha', [source()], access_context=rig.access)
    assert failure.value.reason_code == 'index_manifest_mismatch'
    assert failure.value.details['mismatched'] == ['one']
    assert rig.calls == []


def test_mutating_backend_cannot_change_expected_embedding(rig, monkeypatch):
    sync_index('alpha', [], access_context=rig.access)
    target = rig.collections['project_alpha']
    write = target.upsert

    def corrupt_write(**kwargs):
        kwargs['embeddings'][0][0] = 0.0
        write(**kwargs)

    monkeypatch.setattr(target, 'upsert', corrupt_write)
    with pytest.raises(IndexSyncError) as failure:
        sync_index('alpha', [source()], access_context=rig.access)
    assert failure.value.reason_code == 'index_manifest_mismatch'
    assert failure.value.details['mismatched'] == ['one']


def test_reference_change_does_not_reembed(rig):
    sync_index('alpha', [source()], access_context=rig.access)
    rig.calls.clear()
    result = sync_index('alpha', [source(ref='moved.md')], access_context=rig.access)
    assert result['metadata_updated'] == ['one']
    assert rig.calls == []
    assert rig.collections['project_alpha'].records['one']['metadata']['source_ref'] == 'moved.md'


@pytest.mark.parametrize('scope, manifest, reason', [
    ('beta', [], 'scope_access_denied'),
    ('alpha', [source(), source(scope='beta', key='two')], 'source_scope_mismatch'),
    ('alpha', [source(), source()], 'duplicate_source_id'),
    ('alpha', [source(text=' ')], 'invalid_source_record'),
    ('alpha', [{}], 'invalid_source_record'),
    ('alpha', None, 'invalid_source_manifest'),
])
def test_rejects_invalid_manifest_before_backend_access(rig, scope, manifest, reason):
    with pytest.raises(IndexSyncError) as failure:
        sync_index(scope, manifest, access_context=rig.access)
    assert failure.value.reason_code == reason
    assert rig.collections == {}
    assert rig.calls == []


def test_foreign_metadata_blocks_mutation(rig):
    sync_index('alpha', [source()], access_context=rig.access)
    target = rig.collections['project_alpha']
    target.records['one']['metadata']['scope'] = 'beta'
    with pytest.raises(IndexSyncError) as failure:
        sync_index('alpha', [], access_context=rig.access)
    assert failure.value.reason_code == 'invalid_or_unscoped_index_record'
    assert target.deletes == []
    assert 'one' in target.records


def test_model_mismatch_prevents_writes(rig):
    sync_index('alpha', [source()], access_context=rig.access)
    rig.identity['model_fingerprint'] = 'b' * 64
    rig.calls.clear()
    with pytest.raises(IndexSyncError) as failure:
        sync_index('alpha', [source(text='changed')], access_context=rig.access)
    assert failure.value.reason_code == 'embedding_rejected'
    assert rig.calls == []
    assert rig.collections['project_alpha'].records['one']['document'] == 'original'


def test_retriever_exact_hit_does_not_query_vectors(rig):
    from engine.knowledge.retriever import retrieve
    hit=retrieve("alpha",[source()],access_context=rig.access,source_id="one",query="unrelated",
                 allow_semantic=True,semantic_backend=lambda *a,**kw:pytest.fail("vector used"))
    assert hit["mode"]=="exact" and hit["matches"][0]["text"]=="original"


def test_retriever_no_exact_hit_falls_back_to_vectors(rig):
    from engine.knowledge.retriever import retrieve
    from engine.permissions import PermissionDecision
    calls=[]
    def search(scope, query, *, access_context):
        assert scope=="alpha" and access_context==rig.access
        calls.append(query)
        return {"ids":[["one"]],"metadatas":[[dict(scope=scope,source_id="one",source_ref="notes/one.md",
                source_hash=hashlib.sha256(b"original").hexdigest())]]}
    result=retrieve("alpha",[source()],access_context=rig.access,query="no-match",allow_semantic=True,
                    semantic_permission_check=lambda p,s:PermissionDecision(p=="vector.read","allowed"),semantic_backend=search)
    assert calls==["no-match"] and result["mode"]=="semantic" and result["matches"][0]["text"]=="original"
    with pytest.raises(PermissionError):
        retrieve("alpha",[source()],access_context=rig.access,query="no-match",allow_semantic=True,semantic_backend=search)
    assert calls==["no-match"]


def test_retriever_excludes_inaccessible_sources(rig):
    from engine.knowledge.retriever import retrieve
    denied=source(scope="beta")
    assert retrieve("alpha",[denied],access_context=rig.access,source_id="one")["matches"]==[]
    with pytest.raises(PermissionError):
        retrieve("beta",[denied],access_context=rig.access,source_id="one")


def test_retriever_empty_results_do_not_invent_sources(rig):
    from engine.knowledge.retriever import retrieve
    assert retrieve("alpha",[],query="empty",access_context=rig.access,allow_semantic=True)["matches"]==[]
    assert retrieve("alpha",[source()],source_id="missing",access_context=rig.access)["mode"]=="none"

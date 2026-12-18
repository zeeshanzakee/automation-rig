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
        assert include == ['metadatas']
        return {'ids': list(self.records),
                'metadatas': [dict(row['metadata']) for row in self.records.values()]}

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
    rig.calls.clear()
    manifest = [source('two', 'new', ref='notes/two.md'), source()]
    result = rebuild_index('alpha', manifest, access_context=rig.access)
    assert result['ids'] == sorted(item.source_id for item in manifest)
    assert result['deleted'] == ['stale']
    assert result['upserted'] == ['one', 'two']
    assert rig.calls == ['original', 'new']
    assert target.records['one']['embedding'] == [8.0, 1.0]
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

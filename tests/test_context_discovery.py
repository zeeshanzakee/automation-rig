"""Disposable committed fixtures for TST-RIG-0004.45."""
import json
import subprocess

import pytest

from engine import context_discovery as discovery


def git(root, *args):
    return subprocess.run(['git', '-C', str(root), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repository(tmp_path):
    git(tmp_path, 'init', '-q')
    git(tmp_path, 'config', 'user.name', 'Fixture')
    git(tmp_path, 'config', 'user.email', 'fixture@example.invalid')
    files = {
        'pkg/main.py': 'from .helper import work\nfrom .helper import work\nraise RuntimeError()\ndef run():\n    return work()\n',
        'pkg/helper.py': 'from .deep import hidden\ndef work():\n    return hidden()\n',
        'pkg/deep.py': 'def hidden():\n    return 1\n',
        'other.py': 'class run:\n    pass\n',
        'tests/test_main.py': 'def test_run():\n    assert True\n',
        'sensitive.py': 'API_KEY = "fixture-secret-value"\n',
        'large.py': '#' * 4096,
        'unrelated.py': 'x = 1\n',
    }
    for path, content in files.items():
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding='utf-8')
    (tmp_path / 'link.py').symlink_to('pkg/main.py')
    git(tmp_path, 'add', '.')
    git(tmp_path, 'commit', '-qm', 'fixture')
    commit = git(tmp_path, 'rev-parse', 'HEAD')
    (tmp_path / 'untracked.py').write_text('def run(): pass\n')
    return tmp_path, commit, files


def discover(repository, story, allowed, requirements=(), specs=(), **limits):
    root, commit, _ = repository
    return discovery.discover_context(root, commit, {'id': 'RIG-1', **story},
                                      requirements, specs, allowed, **limits)


def reasons(result):
    return {item['reason'] for item in result['unresolved']}


def test_exact_links_and_symbols(repository):
    story = {'requirement_refs': ['REQ-1'], 'edit_scope': ['pkg/main.py'],
             'symbols': ['pkg/main.py::run']}
    requirements = [{'id': 'REQ-1', 'test_refs': ['TST-1']},
                    {'id': 'REQ-10', 'backlog_refs': ['RIG-10']}]
    specs = [{'id': 'TST-1', 'cases': [{'id': 'CASE-1',
               'pytest_node_id': 'tests.test_main::test_run'}]}]
    result = discover(repository, story, ['pkg/main.py', 'pkg/helper.py', 'tests/test_main.py'],
                      requirements, specs)
    assert result['status'] == 'complete'
    assert result['linked_ids'] == {'requirements': ['REQ-1'], 'test_specs': ['TST-1']}
    assert result['edit_paths'] == ['pkg/main.py']
    assert result['read_paths'] == ['pkg/helper.py', 'pkg/main.py', 'tests/test_main.py']
    assert {'path': 'pkg/main.py', 'symbol': 'run', 'line': 4,
            'source_ref': 'RIG-1'} in result['symbol_refs']
    assert result['test_mappings'] == [{'source_ref': 'CASE-1',
        'pytest_node_id': 'tests.test_main::test_run', 'path': 'tests/test_main.py'}]
    assert any(ref['symbol'] == 'test_run' and ref['source_ref'] == 'CASE-1'
               for ref in result['symbol_refs'])


def test_unresolved_and_ambiguous(repository, monkeypatch):
    original = discovery._git
    calls = []

    def record(root, *args):
        calls.append(args)
        return original(root, *args)

    monkeypatch.setattr(discovery, '_git', record)
    result = discover(repository, {'symbols': ['run', 'absent'],
        'requirement_refs': ['REQ-1', 'REQ-2'], 'new_files': ['future.py'],
        'edit_scope': ['future.py']}, ['pkg/main.py', 'other.py', 'future.py'],
        [{'id': 'REQ-2'}, {'id': 'REQ-2'}])
    assert result['status'] == 'needs_refinement'
    assert reasons(result) == {'unresolved_id', 'ambiguous_id', 'ambiguous_symbol',
                               'unresolved_symbol', 'new_file'}
    assert result['new_file_candidates'] == ['future.py']
    assert not any('future.py' in str(call) for call in calls)
    assert not result['symbol_refs']


def test_authorized_committed_sources_only(repository, monkeypatch):
    root, commit, files = repository
    original = discovery._git
    calls = []

    def record(root, *args):
        calls.append(args)
        return original(root, *args)

    monkeypatch.setattr(discovery, '_git', record)
    denied = discover(repository, {'files_to_read': ['other.py', '../escape.py', '.env']},
                      ['../escape.py', '.env'])
    assert denied['status'] == 'blocked'
    assert not calls
    paths = ['link.py', 'untracked.py', 'sensitive.py', 'pkg', 'pkg/main.py']
    (root / 'pkg/main.py').write_text('def changed(): pass\n')
    result = discover(repository, {'files_to_read': paths, 'symbols': ['pkg/main.py::run']}, paths)
    assert result['status'] == 'blocked'
    assert {'source_rejected', 'not_committed', 'sensitive_content'} <= reasons(result)
    assert result['read_paths'] == ['pkg/main.py']
    assert result['symbol_refs'][0]['symbol'] == 'run'
    assert 'fixture-secret-value' not in json.dumps(result)
    assert 'RuntimeError' not in json.dumps(result)
    blobs = [args[-1] for args in calls if args[:2] == ('cat-file', 'blob')]
    assert sorted(blobs) == sorted(git(root, 'rev-parse', commit + ':' + p)
                                    for p in ('pkg/main.py', 'sensitive.py'))
    assert result['bytes_inspected'] == sum(len(files[p].encode()) for p in ('pkg/main.py', 'sensitive.py'))


def test_bounded_deduplicated_recommendations(repository, monkeypatch):
    paths = ['pkg/main.py', 'pkg/helper.py', 'pkg/deep.py', 'large.py']
    story = {'files_to_read': ['pkg/main.py', 'pkg/main.py']}
    result = discover(repository, story, paths)
    assert result['files_inspected'] == 2
    assert [s['path'] for s in result['selectors']] == ['pkg/helper.py', 'pkg/main.py']
    assert result['selectors'][0]['selection']['symbols'] == ['work']
    assert 'pkg/deep.py' not in result['read_paths']
    limited = discover(repository, story, paths, max_files=1)
    assert limited['files_inspected'] == 1
    assert reasons(limited) == {'file_limit'}
    original = discovery._git

    def metadata_only(root, *args):
        assert args[0] != 'cat-file'
        return original(root, *args)

    monkeypatch.setattr(discovery, '_git', metadata_only)
    limited = discover(repository, {'files_to_read': ['large.py']}, paths, max_bytes=32)
    assert reasons(limited) == {'byte_limit'}
    assert limited['bytes_inspected'] == limited['files_inspected'] == 0
    for invalid in (0, -1, True, 1.5):
        with pytest.raises(ValueError):
            discover(repository, story, paths, max_files=invalid)


def test_zero_provider_repeatability(repository, monkeypatch):
    root, _, _ = repository
    original = discovery._git
    calls = []

    def scoped(root, *args):
        assert args[0] in ('ls-tree', 'cat-file')
        if args[0] == 'ls-tree':
            assert args[-1] in (':(literal)pkg/main.py', ':(literal)pkg/helper.py')
        calls.append(args)
        return original(root, *args)

    monkeypatch.setattr(discovery, '_git', scoped)
    monkeypatch.setattr('socket.socket.connect', lambda *args: pytest.fail('network access'))
    story = {'files_to_read': ['pkg/main.py']}
    paths = ['pkg/main.py', 'pkg/helper.py', 'unrelated.py']
    first = discover(repository, story, paths)
    first_calls = calls.copy()
    calls.clear()
    (root / 'unrelated.py').write_text('x = 2\n')
    before = git(root, 'status', '--porcelain')
    second = discover(repository, story, reversed(paths))
    assert first == second
    assert calls == first_calls
    assert git(root, 'status', '--porcelain') == before
    assert first['status'] == 'complete'
    assert first['read_paths'] == ['pkg/helper.py', 'pkg/main.py']


def test_canonical_story_selectors_round_trip(repository):
    from engine.coding_context import project_python
    root, commit, _ = repository
    path = 'pkg/main.py'
    future = 'tests/test_future.py'
    story = {
        'id': 'RIG-1',
        'files_to_read': [path, 'pkg/helper.py', future],
        'files_to_modify': [future],
        'coding_context_selection': {
            path: {'mode': 'interfaces', 'symbols': ['run']},
        },
        'requirement_refs': ['REQ-1'],
        'test_refs': ['TST-1'],
    }
    result = discovery.discover_context(
        root, commit, story, [{'id': 'REQ-1'}],
        [{'id': 'TST-1', 'cases': [{'id': 'CASE-1',
          'pytest_node_id': 'tests.test_future::test_new'}]}],
        [path, 'pkg/helper.py', future],
    )
    assert result['edit_paths'] == [future]
    assert result['new_file_candidates'] == [future]
    assert result['linked_ids'] == {'requirements': ['REQ-1'], 'test_specs': ['TST-1']}
    assert result['test_mappings'] == [{'source_ref': 'CASE-1',
        'pytest_node_id': 'tests.test_future::test_new', 'path': future}]
    assert reasons(result) == {'new_file'}
    assert future not in result['read_paths']
    selections = {entry['path']: entry['selection'] for entry in result['selectors']}
    assert selections[path] == story['coding_context_selection'][path]
    assert selections['pkg/helper.py'] == {'mode': 'interfaces', 'symbols': ['work']}
    for name, selection in selections.items():
        assert project_python(git(root, 'show', commit + ':' + name), selection)


def test_canonical_invalid_or_missing_selectors_fail_closed(repository):
    root, commit, _ = repository
    result = discover(repository, {'files_to_read': ['unrelated.py']}, ['unrelated.py'])
    assert result['selectors'] == []
    assert reasons(result) == {'selector_symbols_required'}
    denied = discover(repository, {
        'files_to_modify': ['pkg/main.py'],
        'edit_scope': ['other.py'],
        'coding_context_selection': {
            'pkg/main.py': {'mode': 'interfaces', 'symbols': ['run']},
        },
    }, ['pkg/main.py', 'other.py'])
    assert denied['status'] == 'blocked'
    assert denied['edit_paths'] == ['pkg/main.py']
    assert not any(x['path'] == 'other.py' for x in denied['selectors'])
    assert {'conflicting_edit_scope', 'invalid_selector'} <= reasons(denied)

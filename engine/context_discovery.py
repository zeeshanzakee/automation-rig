"""RIG-0004.45: deterministic recommendations from explicitly authorized Git blobs."""
from __future__ import annotations

import ast
from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
import re
import subprocess

from engine.coding_context import project_python
from engine.evidence import _excluded
from engine.git_source_identity import _git
from engine.publish_preflight import suspicious_path


_SECRET = re.compile(
    r'-----BEGIN [A-Z ]*PRIVATE KEY-----|\bAKIA[A-Z0-9]{16}\b|'
    r'\b(?:gh[pousr]_|github_pat_|sk-)[A-Za-z0-9_-]{12,}|'
    r'(?i:\b(?:password|passwd|secret|api[_-]?key|access[_-]?token|token)\b'
    r'[\x22\x27]?\s*[:=]\s*[\x22\x27][^\x22\x27\r\n]+|bearer\s+[\w.-]{8,})'
)
_DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _values(record, *keys):
    for key in keys:
        value = record.get(key, ())
        if isinstance(value, (str, Mapping)):
            yield value
        elif value is not None:
            yield from value


def _records(records):
    if isinstance(records, Mapping):
        return [records] if 'id' in records else list(records.values())
    return list(records)


def _safe_path(path):
    if not isinstance(path, str) or not path or '\\' in path or ':' in path:
        return False
    parsed = PurePosixPath(path)
    return (not parsed.is_absolute() and str(parsed) == path
            and '..' not in parsed.parts and '.git' not in parsed.parts
            and not any(ord(c) < 32 for c in path)
            and not _excluded(parsed) and not suspicious_path(path))


def _git_bytes(root, *args):
    result = _git(root, *args)
    if hasattr(result, 'stdout'):
        if result.returncode:
            raise ValueError('Git read failed')
        result = result.stdout
    return result.encode('utf-8') if isinstance(result, str) else result


def _entry(root, commit, path):
    data = _git_bytes(root, 'ls-tree', '-z', '-l', '--full-tree', commit,
                      '--', ':(literal)' + path)
    if not data:
        return None
    metadata, name = data.rstrip(b'\0').split(b'\t', 1)
    mode, kind, oid, size = metadata.split()
    if (name != path.encode() or mode not in (b'100644', b'100755')
            or kind != b'blob' or not re.fullmatch(b'[0-9a-f]{40,64}', oid)):
        raise ValueError('Nonregular source')
    return oid.decode('ascii'), int(size)


def _imports(tree, path):
    package = list(PurePosixPath(path).parent.parts)
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, None, node.lineno
        elif isinstance(node, ast.ImportFrom):
            prefix = []
            if node.level:
                if node.level > len(package):
                    continue
                prefix = package[:len(package) - node.level + 1]
            module = '.'.join(prefix + (node.module or '').split('.')).strip('.')
            for alias in node.names:
                yield module, alias.name, node.lineno


def discover_context(repo_root, commit, story, approved_requirements,
                     approved_test_specs, authorized_paths, *, max_files=12,
                     max_bytes=65536):
    """Resolve structured references without granting access or reading the checkout.

    Canonical files_to_modify defines edit scope; legacy aliases are supported
    only when that field is absent or identical. An absent committed edit path
    is a new-file candidate, not a missing read-only file. Explicit new_files
    are classified without blob reads. Recommendations use project_python.
    """
    if any(type(n) is not int or n <= 0 for n in (max_files, max_bytes)):
        raise ValueError('Limits must be positive integers')
    if not isinstance(commit, str) or not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', commit):
        raise ValueError('An exact Git commit is required')
    root = Path(repo_root)
    authorized = frozenset(authorized_paths)
    allowed = {p for p in authorized if _safe_path(p)}
    aliases = set(_values(story, 'edit_scope', 'edit_paths'))
    edits = set(_values(story, 'files_to_modify')) if 'files_to_modify' in story else aliases
    configured = story.get('coding_context_selection', {})
    new = set(_values(story, 'new_files', 'new_file_candidates'))
    gaps = set()
    blocked = False
    inspected = 0
    consumed = 0
    sources = defaultdict(set)
    requests = defaultdict(set)
    mappings = set()
    linked = {'requirements': set(), 'test_specs': set()}
    trees = {}
    texts = {}
    definitions = defaultdict(list)
    selected = defaultdict(set)
    refs = set()
    attempted = set()

    def gap(reason, ref='', deny=False):
        nonlocal blocked
        blocked |= deny
        gaps.add((reason, ref))

    def add_path(path, origin):
        if not _safe_path(path):
            gap('unsafe_path', deny=True)
        elif path in new:
            gap('new_file', path)
        elif path not in allowed:
            gap('unauthorized_path', path, True)
        else:
            sources[path].add(origin)

    def collect(record, origin):
        keys = ['files_to_read', 'read_paths', 'paths', 'required_test_files',
                'files_to_modify']
        if record is not story or 'files_to_modify' not in story:
            keys.extend(['edit_scope', 'edit_paths'])
        for path in _values(record, *keys):
            add_path(path, origin)
        for item in _values(record, 'symbols', 'symbol_refs', 'required_symbols'):
            if isinstance(item, Mapping):
                path = item.get('path', '')
                name = item.get('symbol', item.get('name', ''))
            else:
                path, _, name = item.rpartition('::')
            if not isinstance(name, str) or not name.isidentifier():
                gap('invalid_symbol')
                continue
            if path:
                add_path(path, origin)
                if path not in allowed or path in new:
                    continue
            requests[path, name].add(origin)
        for node in _values(record, 'pytest_node_id', 'pytest_node_ids'):
            module, sep, test = node.partition('::')
            if not sep or not test:
                gap('invalid_test_mapping', origin)
                continue
            path = module if module.endswith('.py') else module.replace('.', '/') + '.py'
            add_path(path, origin)
            if path in allowed:
                name = test.split('::')[0].split('[')[0]
                if name.isidentifier():
                    if path not in new:
                        requests[path, name].add(origin)
                    mappings.add((origin, node, path))
                else:
                    gap('invalid_test_mapping', origin)

    story_id = story['id']
    if 'files_to_modify' in story and aliases and aliases != edits:
        gap('conflicting_edit_scope', deny=True)
    collect(story, story_id)
    for path in sorted(edits):
        add_path(path, story_id)
    if not isinstance(configured, Mapping):
        gap('invalid_selector', deny=True)
        configured = {}
    else:
        configured = dict(configured)
        for path, selection in sorted(configured.items()):
            add_path(path, story_id)
            if (not isinstance(selection, Mapping) or set(selection) != {'mode', 'symbols'}
                    or selection['mode'] not in {'interfaces', 'symbols', 'append_only'}
                    or not isinstance(selection['symbols'], list)
                    or any(not isinstance(name, str) or not name.isidentifier()
                           for name in selection['symbols'])
                    or len(set(selection['symbols'])) != len(selection['symbols'])
                    or (selection['mode'] in {'interfaces', 'symbols'} and not selection['symbols'])
                    or (selection['mode'] == 'interfaces' and path in edits)
                    or (selection['mode'] == 'append_only' and path not in edits)):
                gap('invalid_selector', path if _safe_path(path) else '', True)
                continue
            if path in allowed and path not in new:
                for name in selection['symbols']:
                    requests[path, name].add(story_id)
    for path in sorted(new):
        add_path(path, story_id)
    criteria = set(_values(story, 'acceptance_criteria_refs'))
    test_ids = set(_values(story, 'test_refs', 'test_spec_refs', 'test_spec_ids'))
    for group, records, ids in (
        ('requirements', approved_requirements,
         set(_values(story, 'requirement_refs', 'non_functional_requirement_refs', 'requirement_ids', 'requirements'))
         if all(isinstance(x, str) for x in _values(story, 'requirements'))
         else set(_values(story, 'requirement_refs', 'non_functional_requirement_refs', 'requirement_ids'))),
        ('test_specs', approved_test_specs, test_ids),
    ):
        index = defaultdict(list)
        for record in _records(records):
            key = record['id']
            index[key].append(record)
            if (story_id in _values(record, 'backlog_refs', 'story_refs')
                    or criteria.intersection(_values(record, 'acceptance_criteria_refs'))):
                ids.add(key)
        embedded = 'requirements' if group == 'requirements' else 'test_specifications'
        for item in _values(story, embedded):
            ids.add(item['id'] if isinstance(item, Mapping) else item)
        for key in sorted(ids):
            matches = index[key]
            if len(matches) != 1:
                gap('ambiguous_id' if matches else 'unresolved_id', key)
                continue
            record = matches[0]
            linked[group].add(key)
            collect(record, key)
            if group == 'requirements':
                test_ids.update(_values(record, 'test_refs', 'test_spec_refs'))
            else:
                for case in record.get('cases', ()):
                    collect(case, case.get('id', key))

    def inspect(path):
        nonlocal inspected, consumed
        if path in attempted or path not in allowed or path in new:
            return
        attempted.add(path)
        if inspected >= max_files:
            gap('file_limit', path)
            return
        try:
            entry = _entry(root, commit, path)
            if entry is None:
                if path in edits:
                    new.add(path)
                    gap('new_file', path)
                else:
                    gap('not_committed', path)
                return
            oid, size = entry
            if size > max_bytes - consumed:
                gap('byte_limit', path)
                return
            inspected += 1
            consumed += size
            raw = _git_bytes(root, 'cat-file', 'blob', oid)
            if len(raw) != size or b'\0' in raw:
                gap('invalid_source', path, True)
                return
            source = raw.decode('utf-8-sig')
            if _SECRET.search(source):
                gap('sensitive_content', path, True)
                return
            tree = ast.parse(source, filename=path) if path.endswith('.py') else None
            trees[path] = tree
            texts[path] = source
            if tree is not None:
                for node in tree.body:
                    if isinstance(node, _DEFINITIONS):
                        definitions[node.name].append((path, node.lineno))
        except (OSError, ValueError, UnicodeError, RuntimeError, subprocess.SubprocessError):
            gap('source_rejected', path, True)
        except SyntaxError:
            gap('invalid_python', path)

    if any(not path for path, _ in requests):
        for path in sorted(allowed - new):
            if path.endswith('.py'):
                sources[path].add(story_id)
    primary = sorted(sources)
    for path in primary:
        inspect(path)
    for (path, name), origins in sorted(requests.items()):
        if path in new:
            continue
        matches = [(p, line) for p, line in definitions[name] if not path or p == path]
        if len(matches) != 1:
            gap('ambiguous_symbol' if matches else 'unresolved_symbol',
                f'{path}::{name}' if path else name)
            continue
        resolved, line = matches[0]
        selected[resolved].add(name)
        for origin in origins:
            refs.add((resolved, name, line, origin))

    modules = defaultdict(set)
    for path in allowed - new:
        if path.endswith('.py'):
            module = path[:-3].replace('/', '.')
            modules[module.removesuffix('.__init__')].add(path)
    dependencies = defaultdict(set)
    for path in primary:
        tree = trees.get(path)
        if tree is None:
            continue
        selected[path]
        for module, name, line in _imports(tree, path):
            child = '.'.join(filter(None, (module, name)))
            candidates = modules.get(child) or modules.get(module, set())
            if len(candidates) > 1:
                gap('ambiguous_import', f'{path}:{line}')
            elif candidates:
                dependency = next(iter(candidates))
                if dependency != path:
                    dependencies[dependency].add((path, line, name if child not in modules else None))
    for path in sorted(dependencies):
        inspect(path)
        if path not in trees:
            continue
        selected[path]
        for parent, line, name in sorted(dependencies[path], key=lambda x: (x[0], x[1], x[2] or '')):
            origin = f'{parent}:{line}'
            sources[path].add(origin)
            matches = [(p, n) for p, n in definitions.get(name, ()) if p == path]
            if len(matches) == 1:
                selected[path].add(name)
                refs.add((path, name, matches[0][1], origin))
            elif len(matches) > 1:
                gap('ambiguous_symbol', f'{path}::{name}')
    selectors = []
    for path, names in sorted(selected.items()):
        explicit = configured.get(path)
        if explicit is not None:
            if (not isinstance(explicit, Mapping)
                    or set(explicit) != {'mode', 'symbols'}):
                continue
            # Do not rewrite owner-selected symbols or widen editable scope.
            selection = dict(explicit)
            mode = selection['mode']
            if ((mode == 'interfaces' and path in edits)
                    or (mode == 'append_only' and path not in edits)):
                continue
        else:
            # A name-free interface selector is invalid. Recommend unique
            # top-level declarations or report a gap, never invent a symbol.
            if not names:
                names = {name for name, matches in definitions.items()
                         if sum(p == path for p, _ in matches) == 1}
            if not names:
                gap('selector_symbols_required', path)
                continue
            selection = {'mode': 'symbols' if path in edits else 'interfaces',
                         'symbols': sorted(names)}
        try:
            project_python(texts[path], selection)
        except (ValueError, TypeError, KeyError, SyntaxError):
            gap('invalid_selector', path)
            continue
        selectors.append({'path': path, 'selection': selection})
    if not sources and not gaps:
        gap('no_source_references', story_id)
    return {
        'status': 'blocked' if blocked else 'needs_refinement' if gaps else 'complete',
        'linked_ids': {key: sorted(value) for key, value in linked.items()},
        'read_paths': sorted(trees),
        'edit_paths': sorted(p for p in edits if _safe_path(p)),
        'new_file_candidates': sorted(p for p in new if _safe_path(p)),
        'path_refs': [{'path': p, 'source_refs': sorted(sources[p])} for p in sorted(trees)],
        'symbol_refs': [{'path': p, 'symbol': n, 'line': line, 'source_ref': origin}
                        for p, n, line, origin in sorted(refs)],
        'test_mappings': [{'source_ref': origin, 'pytest_node_id': node, 'path': path}
                          for origin, node, path in sorted(mappings) if path in trees or path in new],
        'selectors': selectors,
        'unresolved': [{'reason': reason, 'ref': ref} for reason, ref in sorted(gaps)],
        'files_inspected': inspected,
        'bytes_inspected': consumed,
    }

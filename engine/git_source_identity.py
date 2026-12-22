"""Git-native session identity and read-only owner priority projection.

This is an optional operating-envelope mode. It does not replace evidence
fingerprints, resource permissions or independent acceptance decisions.
"""
from contextvars import ContextVar
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess

from engine.evidence import _excluded, _BACKLOG_LIFECYCLE_FIELDS

BACKLOG = 'rig-build/backlog.json'
COMMIT = re.compile(r'(?:[0-9a-f]{40}|[0-9a-f]{64})\Z')
BRANCH = re.compile(r'refs/heads/[A-Za-z0-9][A-Za-z0-9._/-]*\Z')
priority_projection = ContextVar('owner_priority_projection', default={})


def _git(root, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_OPTIONAL_LOCKS='0', GIT_TERMINAL_PROMPT='0')
    return subprocess.run(['git', '-c', 'core.fsmonitor=false', '-c', 'core.ignorestat=false',
                           '-C', str(root), *args], env=env, check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30).stdout


def _semantic_backlog(data):
    value = json.loads(data)
    if not isinstance(value, dict) or not isinstance(value.get('items'), list):
        raise ValueError('invalid_backlog')
    def normalize(item):
        if not isinstance(item, dict):
            raise ValueError('invalid_backlog_item')
        result = {k: v for k, v in item.items() if k not in _BACKLOG_LIFECYCLE_FIELDS}
        if 'subtasks' in result:
            result['subtasks'] = [normalize(child) for child in result['subtasks']]
        return result
    for field in ('items', 'restoration_records'):
        if field in value:
            value[field] = [normalize(item) for item in value[field]]
    return value


def verify_checkout(root, expected_commit, *, allow_lifecycle=False):
    """Check exact Git HEAD plus tracked/index/untracked state, not source SHA-256.

    The authoritative integration checkout can contain native lifecycle metadata
    changes; arbitrary code, scope, priority and requirement changes are rejected.
    The feature worktree is deliberately not passed to this guard.
    """
    try:
        root = Path(root).resolve(strict=True)
        if not isinstance(expected_commit, str) or not COMMIT.fullmatch(expected_commit):
            return False
        if Path(os.fsdecode(_git(root, 'rev-parse', '--show-toplevel').strip())).resolve() != root:
            return False
        if _git(root, 'rev-parse', '--verify', 'HEAD^{commit}').decode().strip() != expected_commit:
            return False
        # Do not trust an index configured to hide changes from ordinary diff.
        if any(row[:1] == b'S' or row[:1].islower() for row in
               _git(root, 'ls-files', '-v', '-z').split(b'\0') if row):
            return False
        if _git(root, 'ls-files', '--unmerged', '-z'):
            return False
        paths = set()
        for args in [('diff', '--name-only', '--no-renames', '--no-ext-diff', '--no-textconv', '-z', 'HEAD', '--'),
                     ('diff', '--cached', '--name-only', '--no-renames', '--no-ext-diff', '--no-textconv', '-z', 'HEAD', '--'),
                     ('ls-files', '--others', '--exclude-standard', '-z')]:
            paths.update(os.fsdecode(p) for p in _git(root, *args).split(b'\0') if p)
        for path in paths:
            if _excluded(PurePosixPath(path)):
                continue
            if path != BACKLOG or not allow_lifecycle:
                return False
            file = root / path
            if file.resolve(strict=True) != file or not file.is_file():
                return False
            before = _semantic_backlog(_git(root, 'show', f'{expected_commit}:{BACKLOG}'))
            if (_semantic_backlog(file.read_bytes()) != before or
                    _semantic_backlog(_git(root, 'show', f':{BACKLOG}')) != before):
                return False
        # Detect an obvious concurrent checkout during inspection.
        return _git(root, 'rev-parse', '--verify', 'HEAD^{commit}').decode().strip() == expected_commit
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return False


def read_owner_priorities(root, ref):
    """Read one committed canonical backlog revision, never candidate inputs.

    Only priority and priority_group are projected. Missing/new task IDs cannot
    expand the session allowlist, readiness, dependencies, or edit scope.
    """
    if not isinstance(ref, str) or not BRANCH.fullmatch(ref):
        raise ValueError('invalid_owner_priority_ref')
    try:
        _git(root, 'check-ref-format', ref)
        commit = _git(root, 'rev-parse', '--verify', ref + '^{commit}').decode().strip()
        if not COMMIT.fullmatch(commit):
            raise ValueError('invalid_owner_priority_commit')
        from engine.backlog import flatten_items, validate_backlog
        backlog = json.loads(_git(root, 'show', f'{commit}:{BACKLOG}'))
        if validate_backlog(backlog):
            raise ValueError('invalid_owner_priority_backlog')
        result = {}
        for task in flatten_items(backlog):
            if task.get('subtasks'):
                continue
            tid, priority, group = task.get('id'), task.get('priority'), task.get('priority_group')
            if isinstance(tid, str) and isinstance(priority, str) and isinstance(group, str):
                if tid in result:
                    raise ValueError('duplicate_owner_priority_task')
                result[tid] = (priority, group)
        return commit, result
    except (OSError, subprocess.SubprocessError, TypeError, KeyError) as exc:
        raise ValueError('owner_priority_ref_unavailable') from exc


def read_owner_plan(path, authority_root):
    """Read a mutable operator-only plan without accepting candidate writes.

    The native controller persists the selected plan before dispatch, so edits
    affect pending work only. Capability, budget and independent gates remain
    enforced by the registered execution path.
    """
    from engine.platform_support import require_native_effects
    require_native_effects()
    import stat
    path, authority_root = Path(path), Path(authority_root)
    if (not path.is_absolute() or not authority_root.is_absolute()
            or not path.is_relative_to(authority_root) or path == authority_root
            or '..' in path.relative_to(authority_root).parts):
        raise ValueError('owner_plan_boundary_invalid')
    directories = []
    try:
        if authority_root.resolve(strict=True) != authority_root:
            raise ValueError('owner_plan_boundary_invalid')
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        directories.append(os.open(authority_root, flags))
        for part in path.relative_to(authority_root).parts[:-1]:
            directories.append(os.open(part, flags, dir_fd=directories[-1]))
        for fd in directories:
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise ValueError('owner_plan_directory_not_private')
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=directories[-1])
        with os.fdopen(fd, 'rb') as stream:
            before = os.fstat(stream.fileno())
            if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid()
                    or before.st_mode & 0o077 or before.st_nlink != 1):
                raise ValueError('owner_plan_not_private')
            data = stream.read(8 * 1024 * 1024 + 1)
            after = os.fstat(stream.fileno())
        current = path.lstat()
        identity = lambda info: (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        if len(data) > 8 * 1024 * 1024 or identity(before) != identity(after) or identity(after) != identity(current):
            raise ValueError('owner_plan_changed_during_read')
        return data
    except OSError as exc:
        raise ValueError('owner_plan_unavailable') from exc
    finally:
        for fd in reversed(directories):
            os.close(fd)

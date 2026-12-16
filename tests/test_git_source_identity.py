"""Real Git checks; no provider or sandbox assertions."""
import json
from pathlib import Path
import subprocess

import pytest
from engine.git_source_identity import verify_checkout, read_owner_priorities, priority_projection
from engine.delivery import order_candidates
from engine.backlog import flatten_items

ROOT = Path(__file__).resolve().parents[1]


def git(root, *args):
    return subprocess.check_output(['git','-C',str(root),*args], stderr=subprocess.PIPE).decode().strip()


@pytest.fixture
def repo(tmp_path):
    root=tmp_path/'controller';root.mkdir()
    git(root,'init','-q');git(root,'config','user.name','Fixture');git(root,'config','user.email','fixture@example.invalid')
    (root/'rig-build').mkdir()
    (root/'rig-build/backlog.json').write_bytes((ROOT/'rig-build/backlog.json').read_bytes())
    (root/'source.py').write_text('before\n')
    git(root,'add','.');git(root,'commit','-qm','baseline');git(root,'branch','-M','controller')
    return root,git(root,'rev-parse','HEAD')


def test_clean_git_checkout_and_feature_edits_are_independent(repo,tmp_path):
    root,sha=repo
    candidate=tmp_path/'feature';git(root,'worktree','add','-qb','feature',str(candidate),sha)
    (candidate/'source.py').write_text('after\n')
    assert verify_checkout(root,sha)
    assert not verify_checkout(candidate,sha)


@pytest.mark.parametrize('kind',['modified','staged','untracked','deleted','commit','hidden-index','symlink'])
def test_git_guard_rejects_unexpected_changes(repo,kind):
    root,sha=repo;file=root/'source.py'
    if kind=='modified':file.write_text('after\n')
    elif kind=='staged':
        file.write_text('after\n');git(root,'add','source.py');file.write_text('before\n')
    elif kind=='untracked':(root/'extra.py').write_text('after\n')
    elif kind=='deleted':file.unlink()
    elif kind=='commit':
        file.write_text('after\n');git(root,'add','.');git(root,'commit','-qm','changed')
    elif kind=='hidden-index':git(root,'update-index','--assume-unchanged','source.py')
    else:file.unlink();file.symlink_to(root/'rig-build/backlog.json')
    assert not verify_checkout(root,sha,allow_lifecycle=True)


def test_native_lifecycle_metadata_allowed_but_scope_and_priority_not(repo):
    root,sha=repo;path=root/'rig-build/backlog.json';data=json.loads(path.read_text())
    task=next(t for t in flatten_items(data) if t['id']=='RIG-0002.5')
    task['status']='ready';path.write_text(json.dumps(data))
    assert not verify_checkout(root,sha)
    assert verify_checkout(root,sha,allow_lifecycle=True)
    task['priority']='P99';path.write_text(json.dumps(data))
    assert not verify_checkout(root,sha,allow_lifecycle=True)


def test_priority_commits_on_owner_branch_do_not_invalidate_controller(repo,tmp_path):
    root,sha=repo;owner=tmp_path/'owner';git(root,'worktree','add','-qb','main',str(owner),sha)
    first,priorities=read_owner_priorities(root,'refs/heads/main')
    path=owner/'rig-build/backlog.json';data=json.loads(path.read_text())
    a,b=[next(t for t in flatten_items(data) if t['id']==tid) for tid in ['RIG-0002.5','RIG-0003.3']]
    original=[dict(a),dict(b)]
    # The current controller and source are unchanged. Only owner's committed
    # scheduling metadata may change the order, not the returned task records.
    a['priority']='P8';b['priority']='P0'
    path.write_text(json.dumps(data));git(owner,'add','rig-build/backlog.json');git(owner,'commit','-qm','reprioritise')
    second,updated=read_owner_priorities(root,'refs/heads/main')
    assert first!=second and verify_checkout(root,sha)
    token=priority_projection.set(updated)
    try:
        ranked=order_candidates(original,[a['priority_group'],b['priority_group']],{a['release']:0,b['release']:1})
        assert ranked[0]==original[1]
        assert order_candidates([original[0]],[a['priority_group']],{a['release']:0})==[original[0]]
    finally:priority_projection.reset(token)
    assert priority_projection.get()=={}
    assert priorities['RIG-0002.5'][0]==original[0]['priority']


@pytest.mark.parametrize('ref',['HEAD','refs/tags/v1','--help','refs/heads/missing','refs/heads/bad..ref'])
def test_owner_ref_rejects_invalid_or_missing_refs(repo,ref):
    with pytest.raises(ValueError):read_owner_priorities(repo[0],ref)


def test_owner_plan_is_mutable_but_requires_private_operator_file(tmp_path):
    from engine.git_source_identity import read_owner_plan
    directory=tmp_path/'plans';directory.mkdir(mode=0o700)
    path=directory/'plan.json';path.write_text('{"revision":1}');path.chmod(0o600)
    assert json.loads(read_owner_plan(path,directory))=={'revision':1}
    path.write_text('{"revision":2}')
    assert json.loads(read_owner_plan(path,directory))=={'revision':2}
    path.chmod(0o644)
    with pytest.raises(ValueError):read_owner_plan(path,directory)
    path.unlink();path.symlink_to(tmp_path/'untrusted')
    with pytest.raises(ValueError):read_owner_plan(path,directory)


def test_owner_plan_rejects_group_writable_directory(tmp_path):
    from engine.git_source_identity import read_owner_plan
    directory=tmp_path/'plans';directory.mkdir();directory.chmod(0o775)
    path=directory/'plan.json';path.write_text('{}');path.chmod(0o600)
    with pytest.raises(ValueError):read_owner_plan(path,directory)

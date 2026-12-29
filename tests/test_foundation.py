import json
import errno
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from engine.foundation import available_port, provision, discover, emit, events, ROOT, read
from engine.monitor import create_app
import tools.workspace.discover as workspace_discovery

@pytest.fixture(autouse=True)
def isolated_event_state(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR", str(tmp_path.with_name(tmp_path.name + "-operational-fixture")))


@pytest.mark.unit
def test_catalogue():
    assert len(list((ROOT/'agents').glob('*.json')))==10
    skills=[read(p) for p in (ROOT/'skills').rglob('*.json')]
    continuation_skills={
        'delivery.activate_story','delivery.plan_session','delivery.plan_source',
        'delivery.prepare_interpreter','delivery.reconcile_story',
        'delivery.refine_readiness','delivery.refine_source',
    }
    assert continuation_skills <= {s['id'] for s in skills}
    adam_commissioning_skills={'intake.match_rules','intake.provision','requirements.inspect','requirements.interpret','architecture.assess_dependencies','architecture.propose_semantic','delivery.record_proposals'}
    adam_commissioning_skills |= set(['design.assess', 'design.compose', 'design.define_experience', 'design.define_language', 'design.manage_assets', 'design.prototype', 'design.retrieve_patterns', 'design.validate', 'knowledge.plan_synchronisation', 'release.plan_rollback', 'testing.validate_visual'])
    project_skills = {
        'development.merge_local', 'testing.check_local', 'quality.assess_local', 'release.promote_local', 'release.login_local', 'release.rollback_local',
        "testing.test_csv", "development.prepare_csv", "development.integrate_csv",
        "development.commit_csv", "release.gate_csv", "quality.prepare_review",
        "quality.interpret_review",
    }
    adam_commissioning_skills |= project_skills | {'common.consult'}
    assert adam_commissioning_skills <= {s['id'] for s in skills}
    assert len([s for s in skills if s['id'] not in continuation_skills | adam_commissioning_skills])==69
    assert len(skills)==69+len(continuation_skills)+len(adam_commissioning_skills)
    tools={read(p)['id'] for p in (ROOT/'tools').rglob('*.json')}
    assert all(set(s['proposed_tool_sequence'])<=tools for s in skills)
    approved_active = {
        'delivery.manage_backlog',
        'delivery.plan_self', 'delivery.prepare_worktree',
        'development.implement', 'development.prepare_changeset', 'development.commit_changeset',
        'development.integrate_candidate', 'testing.execute_retained', 'quality.evaluate_gate',
        'intake.parse', 'intake.classify', 'intake.resolve_target', 'intake.validate',
        'intake.match_rules', 'intake.interpret', 'intake.provision',
        'release.prepare_integrated_manifest',
        'architecture.assess','architecture.retrieve_patterns','architecture.design','architecture.define_interfaces','architecture.manage_decisions','architecture.validate','architecture.assess_dependencies','architecture.propose_semantic','delivery.validate_traceability',
        'requirements.extract','requirements.manage','requirements.define_acceptance','requirements.assess_impact','requirements.identify_gaps','requirements.validate','requirements.inspect','requirements.interpret',
    } | {'delivery.activate_story', 'delivery.plan_session', 'delivery.prepare_interpreter', 'delivery.reconcile_story', 'delivery.refine_source'}
    # Wave 1 registers four reusable common skills. Persistence is registered
    # but is not activated for any agent or granted runtime authority.
    approved_active |= {'delivery.decompose','delivery.record_proposals','delivery.manage_plan','delivery.resolve_dependencies','delivery.assess_progress','delivery.plan_source','delivery.refine_readiness'}
    approved_active |= {
        'common.read_artefact', 'common.compare_artefacts',
        'common.validate_contract', 'common.persist_artefact',
        'common.retrieve_context', 'common.retrieve_knowledge', 'common.consult',
    }
    approved_active |= set(['design.assess', 'design.compose', 'design.define_experience', 'design.define_language', 'design.manage_assets', 'design.prototype', 'design.retrieve_patterns', 'design.validate', 'development.analyse', 'development.fix', 'development.manage_dependencies', 'development.refactor', 'development.scaffold', 'knowledge.aggregate', 'knowledge.assess_effectiveness', 'knowledge.capture', 'knowledge.deduplicate', 'knowledge.detect_patterns', 'knowledge.plan_synchronisation', 'knowledge.recommend', 'quality.assess_code', 'quality.assess_compliance', 'quality.assess_security', 'quality.review_changes', 'quality.validate_traceability', 'release.package', 'release.plan_rollback', 'release.prepare', 'release.verify', 'testing.analyse_failure', 'testing.assess_coverage', 'testing.design', 'testing.execute', 'testing.generate', 'testing.report', 'testing.validate_visual'])
    approved_active |= project_skills
    assert {s['id'] for s in skills if s['status']=='active'} == approved_active
    assert all(s['status']=='planned' for s in skills if s['id'] not in approved_active)

@pytest.mark.integration
def test_provision(tmp_path):
    p=provision('demo','Demo',tmp_path)
    assert (p/'.git').exists() and (p/'monitoring/start.py').exists()
    assert len(discover(tmp_path))==1
    with pytest.raises(FileExistsError): provision('demo','Demo',tmp_path)
    with pytest.raises(Exception): provision('../bad','Bad',tmp_path)
    assert events(tmp_path)[0]['event_type']=='workspace.created'

@pytest.mark.integration
def test_scope_and_invalid_edit(tmp_path):
    p=provision('demo','Demo',tmp_path); provision('other','Other',tmp_path)
    emit(tmp_path,'demo','usage.recorded',{'tokens':123},'central')
    c=TestClient(create_app(tmp_path,'demo'))
    s=c.get('/api/snapshot').json(); assert len(s['projects'])==1
    assert 'tokens' not in json.dumps(s)
    (p/'backlog.json').write_text('{bad')
    assert c.get('/api/snapshot').json()['projects'][0]['warnings']
    assert len(TestClient(create_app(tmp_path)).get('/api/snapshot').json()['projects'])==2

@pytest.mark.unit
def test_authorised_workspace_discovery_filters_unrelated_records(monkeypatch, tmp_path):
    # No catalogue scan: only the exact stable Rig Build manifest is read.
    manifest_dir=tmp_path/'rig-build';manifest_dir.mkdir()
    manifest=manifest_dir/'project.json'
    manifest.write_text(json.dumps({'id':'rig-build','name':'Automation Rig Build','type':'rig_development','port':9001}))
    other=tmp_path/'projects/other';other.mkdir(parents=True)
    (other/'project.json').write_text('{invalid')
    monkeypatch.setattr(workspace_discovery,'FOUNDATION_ROOT',tmp_path)
    opened=[]
    def exact_read(path):
        opened.append(path);assert path==manifest
        return json.loads(path.read_text())
    monkeypatch.setattr(workspace_discovery,'read',exact_read)
    result=workspace_discovery.run({'workspace_root_id':'rig-build'}, {})
    assert result['status']=='discovered'
    assert result['workspaces']==[{'id':'rig-build','name':'Automation Rig Build','type':'rig_development'}]
    assert result['warnings']==[]
    assert opened==[manifest]


@pytest.mark.unit
def test_authorised_workspace_discovery_warns_for_invalid_manifest(monkeypatch, tmp_path):
    manifest_dir=tmp_path/'rig-build'; manifest_dir.mkdir(); (manifest_dir/'project.json').write_text('{invalid')
    monkeypatch.setattr(workspace_discovery, 'FOUNDATION_ROOT', tmp_path)
    monkeypatch.setattr(workspace_discovery, 'read', lambda _path: (_ for _ in ()).throw(ValueError('invalid json')))

    result = workspace_discovery.run({'workspace_root_id':'rig-build'}, {})

    assert result['status']=='discovered'
    assert result['workspaces']==[]
    assert result['warnings']==[{'code':'invalid_manifest','path':'rig-build/project.json'}]


class _FreeSocket:
    def __init__(self, attempts, error=None):
        self.attempts = attempts
        self.error = error

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def bind(self, address):
        self.attempts.append(address[1])
        if self.error:
            raise self.error


def _port_config(root, port_range):
    config = root / 'config' / 'rig.json'
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({'version': 'test', 'timezone': 'UTC', 'dashboard_port_range': port_range}))


def test_port_allocator_skips_chroma_and_existing_manifest_ports(monkeypatch, tmp_path):
    _port_config(tmp_path, [8000, 9002])
    manifest = tmp_path / 'projects' / 'existing' / 'project.json'
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({'id': 'existing', 'name': 'Existing', 'type': 'project', 'port': 9000}))
    attempts = []
    monkeypatch.setattr('engine.foundation.socket.socket', lambda: _FreeSocket(attempts))

    result = available_port(tmp_path)

    assert result == 8001
    assert attempts == [8001]


def test_port_allocator_honours_configured_range(monkeypatch, tmp_path):
    _port_config(tmp_path, [9300, 9301])
    attempts = []
    monkeypatch.setattr('engine.foundation.socket.socket', lambda: _FreeSocket(attempts))

    assert available_port(tmp_path) == 9300
    assert attempts == [9300]


@pytest.mark.integration
def test_concurrent_project_provisioning_persists_distinct_ports(tmp_path):
    _port_config(tmp_path, [9300, 9301])
    with ThreadPoolExecutor(max_workers=2) as pool:
        paths = list(pool.map(lambda values: provision(*values, root=tmp_path), [('alpha', 'Alpha'), ('beta', 'Beta')]))

    ports = [json.loads((path / 'project.json').read_text())['port'] for path in paths]
    assert sorted(ports) == [9300, 9301]


def test_port_allocator_propagates_eperm_as_permission_failure(monkeypatch, tmp_path):
    _port_config(tmp_path, [9300, 9301])
    attempts = []
    error = PermissionError(errno.EPERM, 'operation not permitted')
    monkeypatch.setattr('engine.foundation.socket.socket', lambda: _FreeSocket(attempts, error))

    with pytest.raises(PermissionError):
        available_port(tmp_path)
    assert attempts == [9300]

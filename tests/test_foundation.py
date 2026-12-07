import json
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from engine.foundation import provision, discover, emit, events, ROOT, read
from engine.monitor import create_app

def test_catalogue():
    assert len(list((ROOT/'agents').glob('*.json')))==9
    skills=[read(p) for p in (ROOT/'skills').rglob('*.json')]
    assert len(skills)==62
    tools={read(p)['id'] for p in (ROOT/'tools').rglob('*.json')}
    assert all(set(s['proposed_tool_sequence'])<=tools for s in skills)
    assert all(s['status']=='planned' for s in skills)

def test_provision(tmp_path):
    p=provision('demo','Demo',tmp_path)
    assert (p/'.git').exists() and (p/'monitoring/start.py').exists()
    assert len(discover(tmp_path))==1
    with pytest.raises(FileExistsError): provision('demo','Demo',tmp_path)
    with pytest.raises(Exception): provision('../bad','Bad',tmp_path)
    assert events(tmp_path)[0]['event_type']=='workspace.created'

def test_scope_and_invalid_edit(tmp_path):
    p=provision('demo','Demo',tmp_path); provision('other','Other',tmp_path)
    emit(tmp_path,'demo','usage.recorded',{'tokens':123},'central')
    c=TestClient(create_app(tmp_path,'demo'))
    s=c.get('/api/snapshot').json(); assert len(s['projects'])==1
    assert 'tokens' not in json.dumps(s)
    (p/'backlog.json').write_text('{bad')
    assert c.get('/api/snapshot').json()['projects'][0]['warnings']
    assert len(TestClient(create_app(tmp_path)).get('/api/snapshot').json()['projects'])==2

import sys
import importlib.util
from pathlib import Path
import subprocess
from engine.publish_preflight import scan,suspicious_path

ROOT=Path(__file__).resolve().parents[1]

def test_setup_check_only_does_not_write(tmp_path,monkeypatch):
    monkeypatch.setenv('AUTOMATION_RIG_STATE_DIR',str(tmp_path/'state'))
    result=subprocess.run([sys.executable,str(ROOT/'setup.py'),'--check-only'],capture_output=True,text=True,check=True)
    assert '"services_started": false' in result.stdout
    assert not (tmp_path/'state').exists()

def test_machine_id_is_stable(tmp_path):
    spec=importlib.util.spec_from_file_location('rig_setup',ROOT/'setup.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    assert module.machine_identity(tmp_path)==module.machine_identity(tmp_path)
    assert (tmp_path/'machine-id').stat().st_mode&0o077==0

def test_publishing_scan_never_emits_secret(tmp_path):
    subprocess.run(['git','init',str(tmp_path)],check=True,capture_output=True)
    value='ghp_'+'X'*35
    (tmp_path/'auth.json').write_text(value)
    subprocess.run(['git','-C',str(tmp_path),'add','auth.json'],check=True)
    issues=scan(tmp_path)
    assert {i['kind'] for i in issues}=={'tracked_sensitive_path','potential_secret'}
    assert value not in str(issues)
    assert not suspicious_path('.env.example')

import json, sqlite3, os, tempfile, re, uuid, shutil, subprocess, socket
from pathlib import Path
from datetime import datetime, timezone
from jsonschema import validate
ROOT = Path(__file__).resolve().parents[1]
def read(path): return json.loads(path.read_text())
def check(name, data): validate(data, read(ROOT/'contracts'/f'{name}.v1.schema.json')); return data
def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd,'w') as f: json.dump(data,f,indent=2); f.write('\n'); f.flush(); os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)
def db(root=ROOT):
    p=root/'runtime/state/rig.db'; p.parent.mkdir(parents=True,exist_ok=True)
    c=sqlite3.connect(p,timeout=15); c.execute('PRAGMA journal_mode=WAL')
    c.execute('CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL)')
    return c
def emit(root, project, kind, payload, visibility='workspace'):
    with db(root) as c:
        seq=c.execute('INSERT INTO events(body) VALUES (?)',('{}',)).lastrowid
        event=dict(sequence=seq,event_id=str(uuid.uuid4()),timestamp=datetime.now(timezone.utc).isoformat(),event_type=kind,project_id=project,visibility=visibility,payload=payload)
        check('event',event); c.execute('UPDATE events SET body=? WHERE seq=?',(json.dumps(event),seq))
    c.close(); return event
def events(root, after=0, scope=None):
    with db(root) as c: rows=c.execute('SELECT body FROM events WHERE seq>? ORDER BY seq',(after,)).fetchall()
    c.close(); data=[json.loads(x[0]) for x in rows]
    # Explicit safe projection, not arbitrary payload forwarding.
    if scope is not None:
        data=[{**e,'payload':{k:v for k,v in e['payload'].items() if k in ('status','path') and isinstance(v,str)}} for e in data if e['project_id']==scope and e['visibility']=='workspace' and e['event_type'] in ('workspace.created','backlog.updated','requirements.updated')]
    return data
def discover(root=ROOT):
    paths=[root/'rig-build/project.json',*sorted((root/'projects').glob('*/project.json'))]; out=[]
    for p in paths:
        try:
            if p.is_symlink() or p.parent.is_symlink(): continue
            m=check('project',read(p)); out.append((p.parent,m))
        except (OSError,ValueError,Exception): continue
    return out
def available_port(root):
    used={8000,*[m['port'] for _,m in discover(root)]}
    for port in range(8001,9000):
        if port in used: continue
        with socket.socket() as s:
            try: s.bind(('127.0.0.1',port)); return port
            except OSError: pass
    raise RuntimeError('No free dashboard port')
def populate(path, manifest):
    atomic(path/'project.json',check('project',manifest))
    atomic(path/'backlog.json',{'items':[]})
    for name in ('intents','functional','non-functional','constraints','acceptance_criteria','traceability'):
        atomic(path/'requirements'/f'{name}.json',{'items':[]})
    (path/'requirements/vision.md').write_text('# Project vision\n')
    (path/'requirements/change_log.jsonl').touch()
    for name in ('components','interfaces'): atomic(path/'architecture'/f'{name}.json',{'items':[]})
    (path/'architecture/architecture.md').write_text('# Architecture\n')
    for name in ('roadmap','epics','milestones','dependencies','releases'): atomic(path/'delivery'/f'{name}.json',{'items':[]})
    for d in ('architecture/decisions','src','tests','contracts','.rig/executions','.rig/artefacts','.rig/quality'): (path/d).mkdir(parents=True,exist_ok=True)
    shutil.copytree(ROOT/'templates/monitoring/base',path/'monitoring')
    atomic(path/'monitoring/config.json',{'scope':manifest['id'],'port':manifest['port'],'template_version':'0.1.0'})
    (path/'README.md').write_text('# '+manifest['name']+'\n')
    (path/'AGENTS.md').write_text('Follow the canonical Automation Rig AGENTS.md and assigned task scope.\n')
    (path/'.gitignore').write_text('.rig/\n__pycache__/\n.env\n')
def provision(slug,name,root=ROOT):
    check('project',dict(id=slug,name=name,type='project',port=8002))
    if slug=='rig-build': raise ValueError('Reserved identifier')
    parent=root/'projects'; parent.mkdir(parents=True,exist_ok=True)
    if parent.is_symlink(): raise ValueError('Symlinked project directory')
    target=parent/slug
    if target.exists() or target.is_symlink(): raise FileExistsError(target)
    stage=Path(tempfile.mkdtemp(prefix='.stage-',dir=parent))
    try:
        populate(stage,dict(id=slug,name=name,type='project',port=available_port(root)))
        subprocess.run(['git','init','-q',str(stage)],check=True,timeout=15)
        stage.rename(target)
    finally:
        if stage.exists(): shutil.rmtree(stage)
    emit(root,slug,'workspace.created',{'status':'created'})
    return target

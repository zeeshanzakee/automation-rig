from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, StreamingResponse
import asyncio, json, hashlib
from engine.foundation import ROOT, discover, read, check, events

def create_app(root=ROOT,scope=None):
    app=FastAPI(title='Automation Rig Monitoring'); valid={}
    def snapshot():
        rows=[]
        for path,m in discover(root):
            if scope is not None and m['id']!=scope: continue
            data={}; errors=[]
            for f in [path/'backlog.json',*sorted((path/'requirements').glob('*.json'))]:
                key=str(f.relative_to(path)); cache=(m['id'],key)
                try:
                    if f.is_symlink() or f.parent.is_symlink(): raise ValueError('Symlink not allowed')
                    val=check('backlog' if key=='backlog.json' else 'requirements',read(f)); valid[cache]=val
                except Exception: errors.append(key+' invalid or unreadable'); val=valid.get(cache,{'items':[]})
                # workspace display intentionally only permits basic delivery fields
                data[key]={'items':[{k:i[k] for k in ('id','title','status') if k in i} for i in val['items']]}
            rows.append({'manifest':m,'artefacts':data,'warnings':errors})
        ev=events(root,scope=scope)
        return {'projects':rows,'events':ev[-50:],'watermark':max((e['sequence'] for e in ev),default=0)}
    @app.get('/api/snapshot')
    def api_snapshot(): return snapshot()
    @app.get('/api/events')
    async def stream(request:Request):
        async def generate():
            # Full scoped snapshot on connection and on changes; no page reload.
            old=None; tick=0
            while not await request.is_disconnected():
                s=await asyncio.to_thread(snapshot); raw=json.dumps(s,sort_keys=True); h=hashlib.sha256(raw.encode()).hexdigest()
                if h!=old:
                    yield f'event: snapshot\ndata: {raw}\n\n'; old=h
                elif tick%15==0: yield ': heartbeat\n\n'
                tick+=1; await asyncio.sleep(1)
        return StreamingResponse(generate(),media_type='text/event-stream',headers={'Cache-Control':'no-cache','X-Accel-Buffering':'no'})
    @app.get('/',response_class=HTMLResponse)
    def home():
        file=(root/'monitoring/frontend/index.html') if scope is None else next((p/'monitoring/frontend/index.html' for p,m in discover(root) if m['id']==scope),ROOT/'templates/monitoring/base/frontend/index.html')
        return file.read_text()
    return app

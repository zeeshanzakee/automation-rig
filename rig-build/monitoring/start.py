from pathlib import Path
import sys,json
HERE=Path(__file__).resolve().parent
ROOT=next(p for p in HERE.parents if (p/'engine/foundation.py').exists())
sys.path.insert(0,str(ROOT))
from engine.monitor import create_app
import uvicorn
if __name__=='__main__':
    cfg=json.loads((HERE/'config.json').read_text()); uvicorn.run(create_app(ROOT,cfg['scope'],port=cfg['port'],enforce_loopback=True),host='127.0.0.1',port=cfg['port'])

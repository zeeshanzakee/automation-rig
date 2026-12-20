from pathlib import Path
import sys
import json
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from engine.monitor import create_app
import uvicorn
if __name__=='__main__': uvicorn.run(create_app(),host='127.0.0.1',port=json.loads(Path(__file__).with_name('config.json').read_text())['port'])

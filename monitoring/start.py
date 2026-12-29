from pathlib import Path
import argparse
import json
import secrets
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from engine.monitor import create_app
import uvicorn

if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--enable-controls",action="store_true",help="Enable local owner-only native web controls")
    args=parser.parse_args()
    port=json.loads(Path(__file__).with_name("config.json").read_text())["port"]
    token=secrets.token_urlsafe(32) if args.enable_controls else None
    if token:
        print("Local owner control token (this process only; do not share): "+token,flush=True)
    else:
        from engine.di_owner import supervised
        token=supervised(Path(__file__).resolve().parents[1])
    uvicorn.run(create_app(control_token=token,port=port,enforce_loopback=True),host="127.0.0.1",port=port)

"""Opt-in, checkout-bound owner access for the supervised Mac monitor."""
from datetime import datetime, timezone, timedelta
from pathlib import Path
import argparse
import hashlib
import json
import os
import plistlib
import re
import secrets
import shutil
import socket
import stat
import subprocess
import tempfile
import time

from engine.runtime_paths import shared_state_root
from engine.structured_host import ROOT,private_json
from engine.retained_continuation import require


def location(root,create=False):
    folder=shared_state_root(root)/"di-owner"
    if create:
        folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    st=folder.lstat()
    require(folder.resolve()==folder and stat.S_ISDIR(st.st_mode) and st.st_uid==os.getuid()
            and not st.st_mode&0o077,"private_console_required")
    return folder/(hashlib.sha256(os.fsencode(root)).hexdigest()+".json")


def now():
    return datetime.now(timezone.utc)


def read(root,commit):
    try:
        record=private_json(location(root))
        if (record["commit"]==commit and record["root"]==str(root)
             and now()<datetime.fromisoformat(record["expires"])<=now()+timedelta(hours=48)
             and re.fullmatch("[a-f0-9]{64}",record["token"])):
            return record
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        pass
    return None


def issue(root,commit,auth,node,codex):
    path=location(root,True)
    record=dict(root=str(root),commit=commit,expires=(now()+timedelta(hours=48)).isoformat(),
                token=secrets.token_hex(32),auth=str(auth),node=str(node),codex=str(codex))
    with tempfile.NamedTemporaryFile(mode="w",dir=path.parent,delete=False) as handle:
        json.dump(record,handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(handle.name,path)
    return record


def supervised(root):
    """Read access expires between requests. Never print secrets to launchd."""
    from engine import project_native as native
    try:
        commit=native.git_text(root,"rev-parse","HEAD")
    except Exception:
        return None
    def token():
        record=read(root,commit)
        if record is None:
            return None
        try:
            if native.git_text(root,"rev-parse","HEAD")!=commit:
                return None
            codex=Path(record["codex"])
            node=Path(record["node"])
            if not (codex.is_absolute() and node.is_absolute() and codex.is_file() and node.is_file()):
                return None
            os.environ["RIG_CODEX_AUTH_HOME"]=record["auth"]
            os.environ["RIG_CODEX_NODE_EXECUTABLE"]=str(node)
            os.environ["PATH"]=os.pathsep.join(dict.fromkeys([str(codex.parent),str(node.parent),
                                                *os.environ.get("PATH","/usr/bin:/bin").split(os.pathsep)]))
            return record["token"]
        except Exception:
            return None
    token.controller=commit
    return token


def probe(port):
    from http.client import HTTPConnection
    conn=HTTPConnection("127.0.0.1",port,timeout=3)
    try:
        conn.request("GET","/api/control/config")
        response=conn.getresponse()
        data=json.loads(response.read(16384))
        return data if response.status==200 and type(data) is dict else {}
    except (ValueError,OSError):
        return {}
    finally:
        conn.close()


def restart(root,port):
    # Only the exact, current user launchd job running our monitor may be signalled.
    def output(*argv):
        return subprocess.check_output(argv,timeout=8,stderr=subprocess.DEVNULL,text=True)
    pid=output("/usr/sbin/lsof","-nP","-t","-iTCP:"+str(port),"-sTCP:LISTEN").strip()
    require(pid.isdigit(),"ambiguous_listener")
    found=[]
    for path in (Path.home()/"Library/LaunchAgents").glob("*.plist"):
        try:
            info=path.lstat()
            if path.resolve()!=path or info.st_uid!=os.getuid() or info.st_mode&0o022 or info.st_size>131072:
                continue
            config=plistlib.loads(path.read_bytes())
            argv=config["ProgramArguments"]
            label=config["Label"]
            if (config.get("KeepAlive") is not True or not re.fullmatch("[a-zA-Z0-9._-]+",label)
                or Path(argv[0]).parent!=root/".venv/bin" or not Path(argv[0]).name.startswith("python")):
                continue
            cwd=Path(config.get("WorkingDirectory","/"))
            if not any((cwd/x)==root/"monitoring/start.py" for x in argv[1:]):
                continue
            job=f"gui/{os.getuid()}/{label}"
            job_info=output("/bin/launchctl","print",job)
            if (re.search(r"(?m)^\s*pid = "+pid+r"\s*$",job_info)
                and "path = "+str(path)+"\n" in job_info):
                found.append(job)
        except (OSError,ValueError,TypeError,KeyError,IndexError,plistlib.InvalidFileException,subprocess.SubprocessError):
            continue
    require(len(found)==1,"supervisor_identity_unverified")
    subprocess.run(["/bin/launchctl","kill","SIGTERM",found[0]],check=True,timeout=10)


def main():
    from engine import project_native as native,structured_host as host
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=["connect","disable","restart"],nargs="?",default="connect")
    args=parser.parse_args()
    root=ROOT.resolve()
    if args.action=="disable":
        location(root,True).unlink(missing_ok=True)
        print("Supervised owner access disabled. Existing operations may finish.")
        return
    commit=native.git_text(root,"rev-parse","HEAD")
    require(native.verify_checkout(root,commit),"clean_controller_required")
    host._inventory(root)
    auth,_=host._environment(root)
    from engine.machine_policy import NODE, host_reference
    node=host_reference(root,NODE) or ""
    codex=shutil.which("codex")
    require(Path(node).is_absolute() and os.access(node,os.X_OK) and codex and Path(codex).is_absolute(),
            "codex_or_node_missing")
    port=json.loads((root/"monitoring/config.json").read_text())["port"]
    data=probe(port)
    if args.action=="restart" and data.get("controller")!=commit:
        try:
            restart(root,port)
        except (ValueError,OSError,subprocess.SubprocessError):
            print("Could not verify the supervised restart. Checking console availability.")
        for _ in range(40):
            time.sleep(.5)
            data=probe(port)
            if data.get("controller")==commit:
                break
    if data.get("controller")==commit:
        record=issue(root,commit,auth,node,codex)
        data=probe(port)
        require(data.get("enabled") and "chat-stream" in data.get("operations",[]),"owner_activation_unverified")
        print("Supervised DI · access expires",record["expires"])
        print(f"http://127.0.0.1:{port}/intelligence")
        print("Private owner token (do not share):",record["token"])
        return
    print("Existing supervisor unchanged. Using a temporary loopback console.",flush=True)
    from engine.monitor import create_app
    import uvicorn
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
        token=secrets.token_urlsafe(32)
        print(f"http://127.0.0.1:{port}/intelligence",flush=True)
        print("Private owner token (this process only):",token,flush=True)
        app=create_app(control_token=token,port=port,enforce_loopback=True)
        uvicorn.Server(uvicorn.Config(app)).run(sockets=[sock])


if __name__=="__main__":
    main()

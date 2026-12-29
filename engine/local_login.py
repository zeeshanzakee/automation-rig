"""Per-user launchd adapter. No root, shell expansion, remote targets or credentials in the plist."""
import os
from pathlib import Path
import plistlib
import re
import secrets
import socket
import stat
import sys
import time

from engine import local_records as records
from engine.retained_continuation import require
from engine.project_pilot_authority import valid_project
from tools.project.native import process


BOOT = """import os,sys,subprocess
root,commit,db,wid,port=sys.argv[1:]
env={'PATH':'/usr/bin:/bin','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','HOME':'/var/empty'}
def git(*a):
    return subprocess.check_output(['/usr/bin/git','-c','core.fsmonitor=false','-c','core.hooksPath=/dev/null',*a],cwd=root,env=env,timeout=30)
if git('rev-parse','HEAD').decode().strip()!=commit or git('status','--porcelain','--untracked-files=all'):
    sys.exit(78)
sys.path.insert(0,root)
from engine.local_login import serve
serve(db,wid,int(port))
"""


def configuration(root,commit,path,wid,port):
    require(valid_project(wid) and type(port) is int and 1024<=port<=65535 and
            re.fullmatch('[a-f0-9]{40}',commit),"invalid_service_target")
    label="local.automation-rig."+wid
    return dict(Label=label,ProgramArguments=[str(root/".venv/bin/python"),"-I","-B","-c",BOOT,
                str(root),commit,str(path),wid,str(port)],RunAtLoad=True,
                KeepAlive={"SuccessfulExit":False},ThrottleInterval=60,ProcessType="Background",
                LimitLoadToSessionType="Aqua",Umask=0o077)


def private_file(path,body):
    with os.fdopen(os.open(path,os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_WRONLY,0o600),"wb") as f:
        f.write(body)
        f.flush()
        os.fsync(f.fileno())


def prepare(root,commit,path,wid,port):
    require(sys.platform=="darwin" and os.getuid()!=0 and (root/".venv/bin/python").is_file(),
            "mac_user_and_main_venv_required")
    cfg=configuration(root,commit,path,wid,port)
    target=Path.home()/"Library"/"LaunchAgents"/(cfg["Label"]+".plist")
    require(target.resolve()==target and not target.is_symlink() and not target.exists(),
            "login_service_already_installed_or_linked")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",port))
    return dict(target=str(target),port=port,configuration=cfg)


def install(root,commit,path,wid,review,active):
    require(active() and prepare(root,commit,path,wid,review["port"])==review,"login_target_changed")
    target=Path(review["target"])
    target.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    info=target.parent.stat()
    require(info.st_uid==os.getuid() and not info.st_mode&0o022 and active(),"unsafe_launch_directory")
    private_file(target,plistlib.dumps(review["configuration"]))
    require(active(),"authority_expired_after_plist")
    result=process({"workspace":str(root.parent)},root,
                   ["/bin/launchctl","bootstrap",f"gui/{os.getuid()}",str(target)],active)
    require(result.exit_code==0,"release_installed_login_bootstrap_failed_inspect_plist")
    # Challenge only. Never send a password to a process that might have acquired the port.
    for _ in range(40):
        require(active(),"login_check_authority_expired")
        try:
            from http.client import HTTPConnection
            connection=HTTPConnection("127.0.0.1",review["port"],timeout=1)
            try:
                connection.request("GET","/")
                response=connection.getresponse()
                if response.status==401 and response.getheader("WWW-Authenticate")=='Basic realm="Local records"':
                    return dict(label=review["configuration"]["Label"],port=review["port"],challenge="observed")
            finally:
                connection.close()
        except OSError:
            pass
        time.sleep(.5)
    raise ValueError("release_installed_login_challenge_unconfirmed")


def serve(db,wid,port):
    import uvicorn
    path=Path(db)
    with records.database(path) as conn:
        rev=records.current(conn)[1]
        require(records.bundle(conn,rev)["workspace"]==wid,"wrong_database")
        records.health(conn,rev)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",port))
        cred=path.with_name("login-password")
        if not cred.exists():
            private_file(cred,secrets.token_urlsafe(32).encode())
        info=cred.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid==os.getuid() and info.st_nlink==1
                and not info.st_mode&0o077,"unsafe_login_password")
        password=cred.read_text()
        require(re.fullmatch("[A-Za-z0-9_-]{43}",password),"invalid_login_password")
        uvicorn.Server(uvicorn.Config(records.server(path,port,password,wid),host="127.0.0.1",port=port,
                       access_log=False,proxy_headers=False)).run(sockets=[sock])

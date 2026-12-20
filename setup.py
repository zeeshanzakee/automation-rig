#!/usr/bin/env python3
"""Non-destructive setup of an Automation Rig checkout. Never logs in or starts services."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import uuid
import venv

ROOT=Path(__file__).resolve().parent

def machine_identity(state):
    path=state/'machine-id'
    if path.is_symlink():raise ValueError('machine_identity_symlink')
    if not path.exists():
        try:
            fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(fd,'w') as f:f.write(str(uuid.uuid4())+'\n')
        except FileExistsError:pass
    value=path.read_text().strip()
    uuid.UUID(value)
    return value


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--check-only',action='store_true',help='No writes, installation, login or service launch')
    p.add_argument('--chroma-version',help='Install matching HTTP-only client; required for Chroma connectivity')
    p.add_argument('--test',action='store_true',help='Run complete native regression after setup')
    a=p.parse_args(argv)
    if sys.version_info < (3,11):raise SystemExit('Python 3.11+ required; 3.12 recommended')
    if not shutil.which('git'):raise SystemExit('Git is required')
    from engine.runtime_paths import shared_state_root
    state=shared_state_root(ROOT)
    report={'platform':platform.system(),'architecture':platform.machine(),'python':platform.python_version(),
            'git':bool(shutil.which('git')),'node':bool(shutil.which('node')),'codex':bool(shutil.which('codex')),
            'native_provider_isolation':platform.system()=='Darwin' and Path('/usr/bin/sandbox-exec').is_file(),
            'state_root':str(state),'provider_authenticated':None,'services_started':False}
    if a.check_only:
        print(json.dumps(report,indent=2));return 0
    if platform.system() not in {'Darwin','Linux'}:raise SystemExit('Use macOS or Linux/WSL; Windows native runtime is not supported')
    state.mkdir(parents=True,mode=0o700,exist_ok=True)
    if state.stat().st_mode & 0o077:raise SystemExit('State root must be private (0700)')
    for name in ('state','plans','logs','services','worktrees','operator'):
        path=state/name
        if path.is_symlink():raise SystemExit('State directory symlink rejected')
        path.mkdir(mode=0o700,exist_ok=True)
        if path.stat().st_mode & 0o077:raise SystemExit('State directories must be private')
    report['machine_id']=machine_identity(state)
    env=ROOT/'.venv'
    if env.is_symlink():raise SystemExit('Virtual environment symlink rejected')
    if not env.exists():venv.EnvBuilder(with_pip=True).create(env)
    interpreter=env/'bin/python'
    # Never install the embedded server into the Rig runtime. Resolve the exact
    # optional matching version in the same dependency transaction.
    cmd=[str(interpreter),'-m','pip','install','-r',str(ROOT/'requirements-dev.txt')]
    if a.chroma_version:
        import re
        if not re.fullmatch(r'\d+\.\d+\.\d+(?:\.\d+)?',a.chroma_version):raise SystemExit('Supply an exact Chroma server version')
        cmd.append(f'chromadb-client=={a.chroma_version}')
    subprocess.run(cmd,check=True,cwd=ROOT)
    subprocess.run([str(interpreter),'-c','from chromadb.config import is_thin_client; assert is_thin_client is True, "HTTP-only Chroma client required"'],check=True,cwd=ROOT)
    subprocess.run([str(interpreter),'-c','from engine.registry import validate_registry; errors=validate_registry(); print(errors); raise SystemExit(bool(errors))'],check=True,cwd=ROOT)
    if a.test:subprocess.run([str(interpreter),'-m','pytest','-ra'],check=True,cwd=ROOT)
    print(json.dumps(report,indent=2));return 0

if __name__=='__main__':raise SystemExit(main())

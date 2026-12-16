"""Conservative tracked-path and reachable-history secret checks (not a full scanner)."""
from __future__ import annotations
import argparse
from pathlib import Path, PurePosixPath
import re
import subprocess
import json

# Avoid printing matching values or remote URLs. A full independent secret scan
# is still required before publishing a previously private repository.
SECRET=re.compile(rb'-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----|\b(?:sk-proj-|ghp_|github_pat_)[A-Za-z0-9_\-]{20,}')

def git(repo,*args):
    return subprocess.run(['git','-C',str(repo),*args],capture_output=True,check=True).stdout

def suspicious_path(path):
    p=PurePosixPath(path); n=p.name.lower()
    return n in {'auth.json','credentials.json','runtime-grants.json','.ds_store'} or (n.startswith('.env') and n!='.env.example') or n.endswith(('.pem','.key','.p12','.pfx','.sqlite','.sqlite3','.db')) or bool(set(p.parts)&{'.venv','node_modules','.codex','.ssh'})

def scan(repo,history=False):
    paths=[p.decode('utf-8','surrogateescape') for p in git(repo,'ls-files','-z').split(b'\0') if p]
    issues=[{'kind':'tracked_sensitive_path','path':p} for p in paths if suspicious_path(p)]
    # Read the index, not the working copy; inspect every tracked blob.
    for p in paths:
        try:content=git(repo,'show',':'+p)
        except subprocess.CalledProcessError:
            issues.append({'kind':'unreadable_index_entry','path':p});continue
        if SECRET.search(content):issues.append({'kind':'potential_secret','path':p})
    if history:
        for line in git(repo,'rev-list','--objects','--all').splitlines():
            oid,_,path=line.partition(b' ')
            if git(repo,'cat-file','-t',oid.decode()).strip()!=b'blob':continue
            content=git(repo,'cat-file','blob',oid.decode())
            if SECRET.search(content):issues.append({'kind':'historical_potential_secret','object':oid.decode()})
            if path and suspicious_path(path.decode('utf-8','surrogateescape')) and PurePosixPath(path.decode('utf-8','surrogateescape')).name!='.DS_Store':
                issues.append({'kind':'historical_sensitive_path','object':oid.decode()})
    return issues

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--history',action='store_true');p.add_argument('--repo',type=Path,default=Path.cwd());a=p.parse_args(argv)
    issues=scan(a.repo,a.history);print(json.dumps({'status':'review_required' if issues else 'passed','issues':issues},indent=2));return 2 if issues else 0

if __name__=='__main__':raise SystemExit(main())

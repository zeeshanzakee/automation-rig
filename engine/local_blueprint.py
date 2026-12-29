"""Compile the reviewed records brief. No generated Python, SQL or executable templates."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import tempfile

from engine import local_records as records, project_native as n
from engine.commissioned_inputs import canonical, digest
from engine.retained_continuation import require
from tools.project.native import process

BRIEF="requirements/local-app.json"


def unique(pairs):
    require(len(dict(pairs))==len(pairs),"duplicate_brief_key")
    return dict(pairs)


def compile_brief(p,base,old):
    raw=n.safe_file(p,BRIEF)
    require(len(raw)<=16384 and n.git(p,"show",base+":"+BRIEF)==raw,"commit_brief_first")
    brief=json.loads(raw,object_pairs_hook=unique)
    require(type(brief) is dict and set(brief)=={"title","print_title","theme","fields"} and
            type(brief["fields"]) is list and 1<=len(brief["fields"])<=18,"invalid_brief")
    fields={}
    for f in brief["fields"]:
        require(isinstance(f,dict) and set(f)=={"key","kind","required","label"} and
                isinstance(f["key"],str) and f["key"] not in fields,"invalid_or_duplicate_field")
        fields[f["key"]]={k:v for k,v in f.items() if k!="key"}
    form=dict(title=brief["title"],print_title=brief["print_title"],theme=brief["theme"],order=list(fields))
    app=records.validate(dict(form,fields=fields))
    files={"app/form.json":form,**{"app/fields/"+k+".json":v for k,v in fields.items()}}
    require(old.keys()<=files.keys(),"field_removal_requires_migration")
    inputs={}
    ids={}
    for name,value in files.items():
        body=canonical(value)+b"\n"
        require(len(body)<=2048,"definition_too_large")
        oid=hashlib.sha1(b"blob "+str(len(body)).encode()+b"\0"+body,usedforsecurity=False).hexdigest()
        ids[name]=oid
        if oid!=old.get(name):
            inputs[name]=body.decode()
    require(inputs,"no_definition_changes")
    return dict(app=app,brief_sha256=n.sha(raw),changes=inputs,
                files=ids)


def generate(p,package,sid,active):
    """Two independent indices rooted at the same base. Publish only the verified union."""
    base=package["base"]
    jobs=[("layout",[k for k in package["changes"] if k=="app/form.json"]),
          ("model",[k for k in package["changes"] if k!="app/form.json"])]
    def worker(job):
        role,names=job
        with tempfile.TemporaryDirectory(prefix="rig-index-") as td:
            directory=Path(td).resolve()
            def git(*argv):
                result=process({"workspace":str(p.parent.parent)},p,["/usr/bin/git",*n.GIT_FLAGS,*argv],
                               active,index=directory/"index")
                require(result.exit_code==0,"generation_failed:"+argv[0])
                return result.output.strip()
            git("read-tree",base)
            for i,name in enumerate(names):
                scratch=directory/str(i)
                scratch.write_bytes(package["changes"][name].encode())
                oid=git("hash-object","-w","--no-filters",str(scratch))
                require(oid==package["files"][name],"generated_blob_changed")
                git("update-index","--add","--cacheinfo","100644",oid,name)
            tree=git("write-tree")
            commit=git("-c","user.name=Automation Rig","-c","user.email=automation-rig@localhost",
                       "commit-tree",tree,"-p",base,"-m",sid+" "+role)
            return role,commit
    with ThreadPoolExecutor(max_workers=2) as pool:
        return dict(pool.map(worker,[j for j in jobs if j[1]]))


def exercise(app,valid):
    observations={}
    for key,field in app["fields"].items():
        bad={"money":"1.234","integer":"3.14","date":"2026-02-30","notes":"x"*2001,"text":"x"*161}[field["kind"]]
        for check,value in [("domain",bad),("blank","")]:
            try:
                result=records.values(app,{**valid,key:value})
            except ValueError:
                require(check=="domain" or field["required"] or len(valid)==1,"optional_field_rejected")
                observations[key+"/"+check]="rejected"
            else:
                require(check=="blank" and not field["required"] and result[key]=="","bad_input_accepted")
                observations[key+"/"+check]="allowed"
    return dict(count=len(observations),digest=digest(observations))

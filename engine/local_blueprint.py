"""Compile the reviewed records brief. Produce reviewable sources without executing project code."""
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


def compile_brief(p,base,old,idea=None):
    if idea is not None:
        from engine.local_domain import interpret
        brief=interpret(idea)
        return compile_spec(brief,old,n.sha(idea.encode()))
    raw=n.safe_file(p,BRIEF)
    require(len(raw)<=16384 and n.git(p,"show",base+":"+BRIEF)==raw,"commit_brief_first")
    brief=json.loads(raw,object_pairs_hook=unique)
    return compile_spec(brief,old,n.sha(raw))


def compile_spec(brief,old,source):
    require(type(brief) is dict and set(brief) in ({"title","print_title","theme","fields"},{"title","print_title","theme","fields","rules"}) and
            type(brief["fields"]) is list and 1<=len(brief["fields"])<=18,"invalid_brief")
    fields={}
    for f in brief["fields"]:
        require(isinstance(f,dict) and set(f)=={"key","kind","required","label"} and
                isinstance(f["key"],str) and f["key"] not in fields,"invalid_or_duplicate_field")
        fields[f["key"]]={k:v for k,v in f.items() if k!="key"}
    form=dict(title=brief["title"],print_title=brief["print_title"],theme=brief["theme"],order=list(fields))
    if "rules" in brief:
        form["rules"]=brief["rules"]
    app=records.validate(dict(form,fields=fields))
    files={"app/form.json":form,**{"app/fields/"+k+".json":v for k,v in fields.items()}}
    removed=old.keys()-files.keys()-RUNTIME
    allowed={"app/fields/"+k+".json" for k in app.get("rules",{}).get("aliases",{}).values()}
    require(removed<=allowed,"field_removal_requires_migration")
    inputs={}
    ids={}
    bodies={name:canonical(value)+b"\n" for name,value in files.items()}
    if "rules" in app:
        bodies.update({k:v.encode() for k,v in sources(app).items()})
    require(not (RUNTIME.intersection(old)-bodies.keys()),"implicit_downgrade_denied")
    for name,body in bodies.items():
        require(name in RUNTIME or len(body)<=2048,"definition_too_large")
        ids[name]=blob_id(body)
        if ids[name]!=old.get(name):
            inputs[name]=body.decode()
    inputs.update({k:None for k in sorted(removed)})
    require(inputs,"no_definition_changes")
    return dict(app=app,brief_sha256=source,changes=inputs,
                files=ids)


def generate(p,package,sid,active):
    """Independent indices rooted at the same base. Publish only the verified union."""
    base=package["base"]
    jobs=[("layout",[k for k in package["changes"] if k=="app/form.json"]),
          ("model",[k for k in package["changes"] if k.startswith("app/fields/")]),
          ("frontend",[k for k in package["changes"] if k.endswith(".html")]),
          ("backend",[k for k in package["changes"] if k.endswith(".py")])]
    if "resolved_code" in package:
        jobs=[("integration",package["changed"])]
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
                if name not in package["changes"]:
                    if name in package["files"]:
                        git("update-index","--add","--cacheinfo","100644",package["files"][name],name)
                    else:
                        git("update-index","--force-remove","--",name)
                    continue
                if package["changes"][name] is None:
                    git("update-index","--force-remove","--",name)
                    continue
                scratch=directory/str(i)
                scratch.write_bytes(package["changes"][name].encode())
                oid=git("hash-object","-w","--no-filters",str(scratch))
                require(oid==package["files"][name],"generated_blob_changed")
                git("update-index","--add","--cacheinfo","100644",oid,name)
            tree=git("write-tree")
            commit=git("-c","user.name=Automation Rig","-c","user.email=automation-rig@localhost",
                       "commit-tree",tree,"-p",base,"-m",sid+" "+role)
            return role,commit
    from engine.conversation import emit
    emit("Idris","Preparing independent Git indices · "+", ".join(role for role,names in jobs if names))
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
    rules=app.get("rules",{})
    actual=records.values(app,valid)
    for k in rules.get("positive",[]):
        for value in ("0","-1"):
            try:
                records.values(app,{**valid,k:value})
            except ValueError as exc:
                require(str(exc)=="positive_required_"+k,"unexpected_rule_failure")
            else:
                raise ValueError("positive_rule_failed")
    for c in rules.get("calculations",[]):
        # Probe values are 12 units and 120 cents. Independently check the expected result.
        expected={"*":"14.40","+":"2.40","-":"0.00"}[c["op"]]
        require(actual[c["key"]]==expected,"calculation_mismatch")
    return dict(count=len(observations),digest=digest([observations,actual]))


RUNTIME={"app/runtime/"+k for k in ("model.py","service.py","form.html","print.html","test_contract.py")}


def sources(app):
    """Export reviewable, reproducible sources. The live runtime only consumes validated data."""
    import ast
    config=canonical(app).decode()
    sample={k:{"integer":"3","money":"1.20","date":"2026-01-01"}.get(v["kind"],"Example")
            for k,v in app["fields"].items()}
    records.schedule.sample(app,sample)
    data=records.values(app,sample)
    model=f'''"""Generated application model. Import with the reviewed Rig on PYTHONPATH."""
import json
from engine.local_records import validate, values

APP = validate(json.loads({config!r}))

def submit(fields):
    return values(APP, fields)
'''
    service='''"""Local ASGI factory for this application and its approved active database."""
from .model import APP
from engine.local_records import database, current, bundle, server

def create_app(path, port, password, workspace):
    with database(path) as db:
        active = bundle(db, current(db)[1])
        if active["app"] != APP or active["workspace"] != workspace:
            raise ValueError("wrong_active_application")
    return server(path, port, password, workspace)
'''
    contract=f'''from .model import submit

def test_submission():
    assert submit({dict(sorted(sample.items()))!r}) == {dict(sorted(data.items()))!r}

def test_required():
    try:
        submit({{}})
    except ValueError:
        return
    raise AssertionError("missing fields accepted")
'''
    result={"model.py":model,"service.py":service,"test_contract.py":contract,
            "form.html":records.page(app,"preview","preview",[]).replace('action="/save"','inert'),
            "print.html":records.page(app,"preview","",[],(1,canonical(data).decode(),"Sample"))}
    for name,source in result.items():
        if name.endswith(".py"):
            ast.parse(source)
        require(len(source.encode())<=32768,"generated_file_too_large")
    return {"app/runtime/"+name:body for name,body in result.items()}


def blob_id(body):
    return hashlib.sha1(b"blob "+str(len(body)).encode()+b"\0"+body,usedforsecurity=False).hexdigest()


def verify_output(app,files):
    if "rules" in app:
        for path,body in sources(app).items():
            require(files.get(path)==blob_id(body.encode()),"derived_artifact_changed")
    else:
        require(not RUNTIME.intersection(files),"unexpected_generated_code")


def combine_functions(base,left,right,reason):
    """Three-way merge limited to distinct top-level Python function bodies."""
    import ast

    def split(source):
        lines=source.splitlines(keepends=True)
        try:
            tree=ast.parse(source)
            compile(tree,"<integration>","exec",dont_inherit=True)
        except (SyntaxError,ValueError,RecursionError):
            raise ValueError(reason) from None
        spine=[]
        bodies={}
        cursor=0
        for node in tree.body:
            if not isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):
                continue
            require(node.name not in bodies and not node.decorator_list,reason)
            start=node.body[0].lineno-1
            require(start>=node.lineno and not node.col_offset,reason)
            spine.append((node.name,"".join(lines[cursor:start])))
            bodies[node.name]="".join(lines[start:node.end_lineno])
            cursor=node.end_lineno
        return spine,"".join(lines[cursor:]),bodies

    structure,tail,initial=split(base)
    edits={}
    for source in (left,right):
        signature,end,body=split(source)
        require((signature,end)==(structure,tail),reason)
        for name,value in body.items():
            if value!=initial[name]:
                require(name not in edits or edits[name]==value,reason)
                edits[name]=value
    result="".join(prefix+edits.get(name,initial[name]) for name,prefix in structure)+tail
    require(split(result)==(structure,tail,{**initial,**edits}),reason)
    return result

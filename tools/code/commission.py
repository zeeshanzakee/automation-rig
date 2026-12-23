"""Bounded candidate planning; actual edits stay in Idris's existing lifecycle."""
import ast,re,hashlib
from engine.commissioned_inputs import safe_relative,unique

def analyse_dependencies(v):
    tree=ast.parse(v["source"])
    modules=set()
    for n in ast.walk(tree):
        if isinstance(n,ast.Import):modules.update(a.name.split(".")[0] for a in n.names)
        if isinstance(n,ast.ImportFrom) and n.level==0 and n.module:modules.add(n.module.split(".")[0])
    return {"imports":sorted(modules),"unresolved":sorted(modules-set(v["declared_modules"])),"source_sha256":hashlib.sha256(v["source"].encode()).hexdigest()}
def scaffold(v):
    name=v["module"]
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,49}",name):raise ValueError("module")
    files=[{"path":"src/"+name+"/__init__.py","text":'"""'+name+' package."""\n'},
           {"path":"README.md","text":"# "+name+"\n\n"+v["description"]+"\n"}]
    if v["kind"]=="python_cli":files.append({"path":"src/"+name+"/__main__.py","text":'def main():\n    raise NotImplementedError("Implement approved requirements")\n\nif __name__ == "__main__":\n    main()\n'})
    return {"candidate_files":files,"writes_performed":False}
def edit(v):
    if not safe_relative(v["path"]) or not v["old"] or v["old"]==v["new"]:raise ValueError("edit")
    raw=v["source"];sha=hashlib.sha256(raw.encode()).hexdigest()
    if sha!=v["expected_sha256"] or raw.count(v["old"])!=1:raise ValueError("preimage")
    new=raw.replace(v["old"],v["new"],1)
    if v["path"].endswith(".py"):ast.parse(new)
    return {"path":v["path"],"source_sha256":sha,"candidate_sha256":hashlib.sha256(new.encode()).hexdigest(),"candidate_text":new,"writes_performed":False}
def dependency_plan(v):
    before=unique(v["current"],"name");after=unique(v["requested"],"name")
    for r in list(before.values())+list(after.values()):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*",r["name"]) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){0,3}(?:[A-Za-z0-9.-]+)?",r["version"]):raise ValueError("unpinned_dependency")
    # Normalised distribution names avoid alias/duplicate ambiguity.
    if any(len({re.sub(r"[-_.]+","-",k).lower() for k in rows})!=len(rows) for rows in (before,after)):raise ValueError("duplicate_dependency")
    return {"added":sorted(set(after)-set(before)),"removed":sorted(set(before)-set(after)),
            "changed":sorted(k for k in set(before)&set(after) if before[k]!=after[k]),"requirements":[r["name"]+"=="+r["version"] for _,r in sorted(after.items())],"installed":False}


def registered_preview_dependencies(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'code.preview_dependencies', ['filesystem.read'], analyse_dependencies)


def registered_preview_scaffold(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'code.preview_scaffold', ['filesystem.read'], scaffold)


def registered_preview_fix(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'code.preview_fix', ['filesystem.read'], edit)


def registered_preview_refactor(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'code.preview_refactor', ['filesystem.read'], edit)


def registered_preview_dependency_plan(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'code.preview_dependency_plan', ['filesystem.read'], dependency_plan)

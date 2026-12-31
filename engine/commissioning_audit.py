"""Read-only priority inventory. The canonical backlog retains all lifecycle authority."""
from collections import Counter
import hashlib
import json
from pathlib import Path


def audit(items):
    leaves = [r for r in items if not r.get("subtasks") and r.get("priority") in ("P0","P1")]
    if len({r["id"] for r in leaves}) != len(leaves):
        raise ValueError("duplicate_leaf")
    rows = []
    for r in leaves:
        if r.get("status") in ("verified", "cancelled"):
            continue
        deps = r.get("unverified_dependencies", [])
        refs = r.get("test_refs") or []
        referenced = bool(r.get("implementation_evidence_ref") or r.get("evidence_ref"))
        action = ("review dependencies" if deps else "resolve blocker" if r.get("status")=="blocked"
                  else "check active ownership" if r.get("status")=="active"
                  else "map tests" if not refs else "review evidence" if referenced else "establish evidence")
        rows.append(dict(id=r["id"], title=r.get("title"), owner=r.get("owner"),
                         priority=r["priority"], status=r.get("status"), dependencies=deps,
                         test_refs=refs, referenced=referenced, action=action))
    rows.sort(key=lambda x:(x["priority"],x["id"]))
    return dict(open=len(rows),total=len(leaves),by_priority=dict(Counter(r["priority"] for r in rows)),
                by_owner=dict(Counter(r["owner"] or "unassigned" for r in rows)),items=rows)


def read_file(root, name):
    path = root / name
    try:
        path.relative_to(root)
        if ".." in path.parts or path.resolve(strict=True)!=path or not path.is_file():
            return None
        if path.stat().st_size>8_000_000:
            return None
        return path.read_bytes()
    except (OSError, RuntimeError, ValueError):
        return None


def inspect_checkout(root):
    root=Path(root).resolve(strict=True)
    payload=read_file(root,"rig-build/backlog.json")
    if not payload:
        raise ValueError("canonical_backlog_unavailable")
    records={}
    def visit(r):
        if r["id"] in records:
            raise ValueError("duplicate_id")
        records[r["id"]]=r
        for child in r.get("subtasks",[]):
            visit(child)
    for r in json.loads(payload)["items"]:
        visit(r)
    for r in records.values():
        r["unverified_dependencies"]=[d for d in r.get("dependencies",[]) if
            not isinstance(d,str) or records.get(d,{}).get("status")!="verified"]
    result=audit(records.values())
    result.update(backlog_sha256=hashlib.sha256(payload).hexdigest(),provider_invocations=0)
    for item in result["items"]:
        record=records[item["id"]]
        item["criteria_count"]=len(record.get("acceptance_criteria",[]))
        item["declared_files"]={}
        for name in record.get("files_to_modify",[]):
            if not isinstance(name,str) or Path(name).is_absolute() or ".." in Path(name).parts:
                continue
            raw=read_file(root,name)
            info=dict(sha256=hashlib.sha256(raw).hexdigest() if raw is not None else None)
            if "/manifests/" in name and name.endswith(".json") and raw:
                try:
                    manifest=json.loads(raw)
                    info.update(declaration=manifest.get("status"),bound=bool(manifest.get("entrypoint")))
                except (ValueError,AttributeError):
                    info.update(declaration="invalid")
            item["declared_files"][name]=info
    return result


if __name__=="__main__":
    print(json.dumps(inspect_checkout(Path(__file__).resolve().parents[1]),indent=2))

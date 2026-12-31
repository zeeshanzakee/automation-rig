"""Read-only delivery projections. No second backlog, permissions or AI calls."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess

from engine.backlog import flatten_items
from engine.foundation import check, discover
from engine.platform_support import is_link_or_reparse, platform_status
from engine.runtime_paths import shared_state_database

def safe_json(path, boundary, limit=8_000_000):
    try:
        if not path.is_relative_to(boundary) or path.resolve(strict=True) != path:
            return None
        if any(is_link_or_reparse(p) for p in (path, *path.parents) if p.is_relative_to(boundary)):
            return None
        if not path.is_file() or path.stat().st_size > limit:
            return None
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError, UnicodeError):
        return None

def select(row, keys):
    return {k: row[k] for k in keys if k in row}

def rows(value):
    return [v for v in (value or {}).get("items", []) if isinstance(v, dict)] if isinstance((value or {}).get("items", []), list) else []

def refs(value):
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []

def groups(items, leaves, key, available=True):
    lookup = {i["id"]: i for i in leaves}
    result = []
    for item in items:
        ids = list(dict.fromkeys(refs(item.get(key))))
        counts = Counter(lookup[i].get("status", "unknown") for i in ids if i in lookup)
        result.append({**select(item, ("id","title","status","version","release_ref","milestone_refs","promotion","dependencies")),
                       "linked_leaves": sum(counts.values()) if available else None, "verified_leaves": counts["verified"] if available else None,
                       "unresolved_refs": [i for i in ids if i not in lookup] if available else None, "refs": ids, "status_counts": dict(counts) if available else None})
    return result

def git_status(root, workspace):
    repo = root if workspace == root/"rig-build" else workspace
    if not (repo/".git").exists() or is_link_or_reparse(repo/".git"):
        return {"status":"unavailable"}
    def git(*args):
        return subprocess.check_output(["git","--no-optional-locks","-C",str(repo),*args], text=True,
                                       stderr=subprocess.DEVNULL, timeout=4).strip()
    try:
        # No hooks, network, remote URLs, untracked paths or file contents are returned.
        head = git("rev-parse","HEAD")
        branch = git("rev-parse","--abbrev-ref","HEAD")
        modified = len(git("-c","core.fsmonitor=false","status","--porcelain","--untracked-files=no","--ignore-submodules=all").splitlines())
        # Count unique unmerged paths in the index, even when one has multiple stages.
        unmerged = git("-c","core.fsmonitor=false","ls-files","--unmerged","-z")
        conflicts = len({row.split("\t",1)[-1] for row in unmerged.split("\0") if row})
        verification = ("unresolved_conflict" if conflicts else "working_tree_changed" if modified
                        else "independent_evidence_required")
        return {"status":"observed_local","head":head,"branch":branch,"tracked_changes":modified,
                "conflicts":conflicts,"verification":verification}
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return {"status":"unavailable"}

def test_runs(path, root):
    out = []
    for file in sorted((path/"builds").glob("*/evidence/noah-test-run-*.json"))[:200]:
        data = safe_json(file, path)
        if not data or not isinstance(data.get("result"),dict): continue
        junit = data.get("junit_xml",{})
        digest = junit.get("sha256") if isinstance(junit,dict) else None
        xml = file.with_suffix(".xml")
        authenticated = False
        try:
            if xml.resolve(strict=True)==xml and not is_link_or_reparse(xml) and xml.stat().st_size<=16_000_000:
                authenticated = hashlib.sha256(xml.read_bytes()).hexdigest()==digest
        except OSError: pass
        out.append({"record":file.relative_to(path).as_posix(),**select(data,("finished_at","task_id","test_run_id")),
                    "result":select(data["result"],("outcome","total_count","passed_count","failed_count","blocked_count","skipped_count")),
                    "junit_digest_matches":authenticated,"freshness":"historical; source not revalidated"})
    return sorted(out,key=lambda v:v.get("finished_at",""))

def catalogue(root):
    agents = []
    for p in sorted((root/"agents").glob("*.json")):
        d = safe_json(p,root)
        if d:
            row={**select(d,("id","name","purpose")), "manifest_status":d.get("status","unknown"),
                 "active_skills":refs(d.get("active_skills")), "skills":refs(d.get("skills")),
                 "runtime_authorisation":"not evaluated by dashboard", "operational_acceptance":"not inferred"}
            if d.get("id")=="design":
                row["role"]="optional visual/experience design; no quality or architecture authority"
                row["operational_acceptance"]="pending RIG-0005.39; persona/agent role discrepancy documented"
            agents.append(row)
    skills = []
    for p in sorted((root/"skills").glob("*/*.json")):
        d = safe_json(p,root)
        if d: skills.append(select(d,("id","status","description")))
    tools = []
    for p in sorted((root/"tools").glob("*/manifests/*.json")):
        d = safe_json(p,root)
        if d: tools.append({**select(d,("id","status")), "required_permissions":d.get("permissions",[])})
    return {"agents":agents,"skills":skills,"tools":tools}

def workspace_projection(root, path, manifest):
    warnings=[]
    raw = safe_json(path/"backlog.json",path)
    try:
        if raw is None: raise ValueError()
        check("backlog",raw)
        all_items = flatten_items(raw)
        if len({i["id"] for i in all_items}) != len(all_items): raise ValueError()
    except Exception:
        warnings.append("Backlog invalid or unavailable; counts unavailable.")
        raw={};all_items=[]
    leaves=[select(i,("id","title","status","parent_id","priority","owner","release","milestone_ref","epic_ref","dependencies","requirement_refs","required_tests","test_refs","type","classification","implementation_evidence_ref","evidence_ref","readiness","evidence_status")) for i in all_items if not i.get("subtasks")]
    cancelled = [select(row, ("id", "title", "status")) for row in leaves if row.get("status") == "cancelled"]
    leaves = [row for row in leaves if row.get("status") != "cancelled"]
    # References can contain nested objects; expose only path-like strings, never arbitrary evidence content.
    for i in leaves:
        for k in ("implementation_evidence_ref","evidence_ref"):
            if k in i: i[k]=bool(i[k])
    lookup={i["id"]:i for i in all_items}
    for i in leaves:
        i["unverified_dependencies"]=[d for d in refs(i.get("dependencies")) if lookup.get(d,{}).get("status")!="verified"]
    stats=Counter(i.get("status","unknown") for i in leaves)
    available=bool(raw)
    backlog_digest=hashlib.sha256(json.dumps(raw,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode()).hexdigest() if available else None
    req=[]
    requirement_available=False
    requirement_failed=False
    for file in sorted((path/"requirements").glob("*.json")):
        if file.name in {"acceptance_criteria.json","quality-gates.json","test_specifications.json","traceability.json","intents.json","constraints.json"}: continue
        try:
            data=safe_json(file,path)
            check("requirements",data)
            requirement_available=True
            req.extend(select(i,("id","title","status","design_status","priority","type","backlog_refs","acceptance_criteria_refs","test_refs")) for i in rows(data))
        except Exception:
            requirement_failed=True
            warnings.append(file.name+" invalid or unavailable")
    for r in req:
        r["linked_tasks"]=[i["id"] for i in leaves if r.get("id") in refs(i.get("requirement_refs")) or i["id"] in refs(r.get("backlog_refs"))] if available else None
    from engine.delivery_triage import readiness
    handoffs=readiness(all_items,req,workspace=manifest["id"],complete=requirement_available and not requirement_failed)
    def delivery(name):
        return rows(safe_json(path/"delivery"/(name+".json"),path))
    milestones=groups(delivery("milestones"),leaves,"backlog_refs",available)
    releases=[]
    for r in delivery("releases"):
        related=[m for m in milestones if m["id"] in refs(r.get("milestone_refs"))]
        ids=list(dict.fromkeys(i for m in related for i in m["refs"]))
        releases.extend(groups([{**r,"backlog_refs":ids}],leaves,"backlog_refs",available))
    restoration=[select(i,("id","title","status","backlog_ref","backlog_refs","evidence_refs","target_milestones","record_type")) for i in raw.get("restoration_records",[]) if isinstance(i,dict)]
    def artefact(folder,name,fields):
        return [select(i,fields) for i in rows(safe_json(path/folder/(name+".json"),path))]
    common=("id","title","status","requirement_ref","backlog_ref","backlog_refs","acceptance_criteria_ref","acceptance_criteria_refs","test_ref","test_refs","milestone_ref","evidence_refs")
    from engine.engineering_review import scorecard
    try:
        measures = scorecard(all_items) if available else []
    except (TypeError, ValueError, AttributeError, KeyError):
        warnings.append("Engineering measures unavailable.")
        measures = []
    from engine.coordination import intelligence
    for measure in measures:
        measure.update(workspace=manifest["id"], source_revision=backlog_digest)
    try:
        coordination = intelligence(shared_state_database(root), manifest["id"])
    except ValueError:
        coordination = {"status":"unknown", "signals":[]}
    return {"coordination":coordination,"measures":measures, "manifest":select(manifest,("id","name","type","port")),"warnings":warnings,
            "backlog_source":{"path":"backlog.json","canonical_json_sha256":backlog_digest,"freshness":"current read; acceptance evidence not revalidated"},
            "requirements_available":requirement_available and not requirement_failed,
            "kpi":{"available":available,"leaf_tasks":len(leaves) if available else None,"declared_verified":stats["verified"] if available else None,
                   "status_counts":dict(stats) if available else None,"evidence_referenced":sum(bool(i.get("evidence_ref") or i.get("implementation_evidence_ref")) for i in leaves) if available else None,
                   "blocked_dependencies":sum(bool(i["unverified_dependencies"]) for i in leaves) if available else None},
            "handoffs":handoffs,"cancelled":cancelled,"backlog":leaves,"requirements":req,"milestones":milestones,"releases":releases,
            "epics":groups(delivery("epics"),leaves,"backlog_refs",available),"restoration":restoration,
            "observations":[select(o,("id","title","status","classification","backlog_ref")) for o in delivery("observations")],
            "test_runs":test_runs(path,root),"git":git_status(root,path),
            "traceability":artefact("requirements","traceability",common),
            "quality_gates":artefact("requirements","quality-gates",common),
            "acceptance_criteria":artefact("requirements","acceptance_criteria",common),
            "test_specifications":artefact("requirements","test_specifications",common),
            "components":artefact("architecture","components",("id","title","name","status","type")),
            "interfaces":artefact("architecture","interfaces",("id","title","name","status","type"))}

def sessions(root):
    db=shared_state_database(root)
    if not db.is_file() or db.resolve()!=db: return []
    try:
        with closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True,timeout=2)) as conn:
            vals=conn.execute("SELECT execution_id,idempotency_key,status,current_step,updated_at,steps_json FROM executions WHERE idempotency_key LIKE 'continuation:%' ORDER BY updated_at DESC LIMIT 100").fetchall()
        out=[]
        for eid,key,status,step,updated,raw in vals:
            steps=json.loads(raw)
            cp=steps[0].get("checkpoint",{}) if steps else {}
            active=cp.get("active") or {}
            claim=active.get("remote_claim") or {}
            out.append({"session_id":key.removeprefix("continuation:"),"execution_id":eid,"status":status,"step":step,"updated_at":updated,
                        "active_task_id":active.get("task_id"),"phase":active.get("phase"),"reason_code":cp.get("reason_code"),
                        "priority_revision":cp.get("priority_revision"),"waiting_dependencies":cp.get("waiting_dependencies",{}),
                        "claim":select(claim,("machine_id","session_id","feature_branch","task_id","commit","base_commit","acquired_at","status")) if isinstance(claim,dict) else {}})
        return out
    except (sqlite3.Error,ValueError,TypeError,AttributeError): return []

def approval_inventory(root):
    db=shared_state_database(root).parent/"approvals.db"
    if not db.is_file() or db.resolve()!=db: return []
    try:
        from engine.approvals import ApprovalStore
        with closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True,timeout=2)) as conn:
            identities=conn.execute("SELECT approval_ref FROM approvals ORDER BY rowid DESC LIMIT 100").fetchall()
        store=ApprovalStore(db,read_only=True)
        now=datetime.now(timezone.utc)
        result=[]
        for (ref,) in identities:
            v=store.lookup(ref)
            if v:
                expiry=datetime.fromisoformat(v["expires_at"].replace("Z","+00:00")) if v.get("expires_at") else None
                result.append({"id":ref,**select(v,("approval_kind","principal","action","created_at","expires_at")),
                               "status":"expired" if expiry and expiry<=now else "recorded; current authority not inferred"})
        return result
    except (OSError,sqlite3.Error,ValueError,TypeError): return []

def project(root,scope,workspace=None):
    if scope is not None and workspace not in (None,scope): raise KeyError(workspace)
    allowed=[(p,m) for p,m in discover(root) if scope is None or m["id"]==scope]
    if workspace is not None and workspace not in {m["id"] for _,m in allowed}: raise KeyError(workspace)
    selected=[workspace_projection(root,p,m) for p,m in allowed if workspace is None or m["id"]==workspace]
    result={"mode":"central" if scope is None else "workspace","generated_at":datetime.now(timezone.utc).isoformat(),
            "workspaces":[select(m,("id","name","type","port")) for _,m in allowed],"projects":selected}
    from engine.delivery_triage import portfolio
    result["review_queue"]=portfolio(selected)
    if (scope or workspace) in (None,"rig-build"):
        result.update(catalogue(root))
    if scope is None and workspace is None:
        from engine.commissioning_audit import audit
        rig=next((p for p in selected if p["manifest"]["id"]=="rig-build"),None)
        if rig and rig["kpi"]["available"]:
            result["priority_audit"]=audit(rig["backlog"])
            from engine.commissioning_review import matrix
            try:
                doc=safe_json(root/"rig-build/backlog.json",root)
                report=matrix(doc)
                result["criterion_review"]={"counts":report["coverage"],"rows":[
                    dict(id=r["story"]+" #"+str(r["ordinal"]),story=r["story"],status=r["coverage"],
                         lifecycle=r["lifecycle"],dependencies=r["dependencies_pending"],
                         test_references=len(r["tests"])) for r in report["records"]]}
            except (ValueError,TypeError,KeyError,AttributeError,IndexError):
                result["criterion_review"]={"status":"unavailable","rows":[]}
        from engine.events import read_recent_events
        from engine.project_package import history as package_history
        result["package_history"]=package_history(root,{p["manifest"]["id"] for p in selected})
        from engine.ci_insights import history
        from engine.commissioning_status import project as commissioning
        result["ci_observations"]=history(root);result["commissioning"]=commissioning(root)
        result["sessions"]=sessions(root);result["platform"]=platform_status()
        result["approvals"]=approval_inventory(root)
        result["events"]=[select(e,("sequence","timestamp","event_type","project_id","visibility")) for e in read_recent_events(root,limit=100)]
        result["knowledge"]={name:sum(1 for p in (root/"knowledge"/name).glob("*.json") if p.is_file() and not is_link_or_reparse(p))
                             for name in ("baselines","effectiveness","lessons","optimisations","patterns","recommendations")}
        result["knowledge"]["weekly_reports"]=sum(1 for p in (root/"knowledge/reports/weekly").glob("*.json") if p.is_file() and not is_link_or_reparse(p))
        result["knowledge"]["vector_status"]="not actively probed by projection"
    return result

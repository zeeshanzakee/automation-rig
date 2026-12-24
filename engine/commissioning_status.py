"""Read-only commissioning reconciliation from canonical backlog, not authority."""
from engine.backlog import flatten_items

ROLE_ITEMS={"intake":"RIG-0005.34","requirements":"RIG-0005.35","architecture":"RIG-0005.37","delivery":"RIG-0005.38",
            "design":"RIG-0005.39","development":"RIG-0005.40","testing":"RIG-0005.40","quality":"RIG-0005.41",
            "release":"RIG-0005.41","knowledge":"RIG-0005.42"}

def project(root):
    from engine.delivery_intelligence import safe_json,catalogue
    root=root.resolve()
    source=safe_json(root/"rig-build/backlog.json",root)
    if not source:return {"status":"unavailable","roles":[],"obligations":[]}
    try:
        from engine.foundation import check
        check("backlog",source)
        items={t["id"]:t for t in flatten_items(source)}
    except Exception:return {"status":"unavailable","roles":[],"obligations":[]}
    roles=[]
    for agent in catalogue(root)["agents"]:
        tid=ROLE_ITEMS.get(agent["id"]);task=items.get(tid,{})
        external=task.get("external_delivery",{})
        roles.append({"id":agent["id"],"name":agent.get("name"),"task":tid,"manifest_status":agent.get("manifest_status"),
                     "declared_active_skills":len(agent.get("active_skills",[])),"status":task.get("status","unknown"),
                     "external_publication":external.get("status","not recorded"),"merge_sha":external.get("merge_sha"),
                     "runtime_authorisation":"not evaluated","native_acceptance":"canonical verified" if task.get("status")=="verified" else "pending or unknown"})
    obligations=[]
    for tid,task in items.items():
        increment=task.get("operational_patch3_increment")
        if not increment and tid not in {"RIG-0005.31","RIG-0005.32","RIG-0005.33","RIG-0005.39","RIG-0005.40","RIG-0005.41","RIG-0005.42"}:continue
        obligations.append({"id":tid,"title":task.get("title"),"status":task.get("status"),"remaining":increment.get("remaining") if increment else task.get("description"),
                            "source":"rig-build/backlog.json"})
    return {"status":"available","roles":roles,"obligations":obligations,"basis":"canonical declarations; permissions and current acceptance not re-evaluated"}

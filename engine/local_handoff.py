"""Registered, non-generative handoffs for a reviewed local equipment project."""
import json
import re

from engine import project_native as n
from engine.commissioned_inputs import digest, exact_scope
from engine.conversation import emit
from engine.project_pilot_authority import identity
from engine.retained_continuation import require
from engine.runtime_paths import shared_state_root
from engine.structured_host import private_json

PHASES = {
    "criteria": ("Mary", "Matching the brief to acceptance criteria"),
    "interface": ("Aharon", "Checking the booking interface contract"),
    "language": ("Sarratum", "Checking the header palette and contrast"),
    "dependencies": ("David", "Checking the current project dependency graph"),
    "lesson": ("Khwarizmi", "Preparing a scoped lesson for review"),
}


def proposal(app, idea):
    notes = "notes" in app["fields"]
    checks = ["Save a booking and preserve its equipment, borrower, date and time.",
              "Reject an overlapping reservation for the same equipment and day.",
              "Render the booking slip for printing."]
    if notes:
        checks.append("Accept empty notes and preserve earlier records.")
    requirements = {"items": [dict(id="REQ-001", title=app["title"], description=idea,
                                   status="proposed", acceptance_criteria=checks)]}
    def component(key, kind, deps):
        return dict(id=key, name=key, kind=kind, depends_on=deps, requirement_refs=["REQ-001"])
    contract = dict(type="object", additionalProperties=False,
                    properties={k: {"type": "string"} for k in app["fields"]},
                    required=sorted(k for k, f in app["fields"].items() if f["required"]))
    design = dict(title=app["title"], rationale="Serialize local bookings in one SQLite transaction.",
                  alternatives=["Shared calendar service"], tradeoffs=["Single local installation"],
                  risks=["Local wall time only. Bookings cannot cross midnight."],
                  components=[component("agenda", "web", ["booking"]), component("booking", "service", ["db"]),
                              component("db", "storage", [])],
                  interfaces=[dict(id="reservation", consumer="agenda", provider="booking",
                                   protocol="python-function", description="Booking fields after form decoding",
                                   contract=contract)])
    from engine.local_records import PALETTE
    accent, base = PALETTE[app["theme"]]
    visual = dict(colors=[dict(id="accent", hex=accent), dict(id="header", hex=base)],
                  contrast_pairs=[dict(foreground="accent", background="header", minimum=4.5)])
    return dict(version=1, requirements=requirements, design=design, visual=visual,
                parallel=["layout", "model", "frontend", "backend"],
                after_integration="Verify the exact integration and pause for separate owner activation",
                lesson="One private proposal derived from the tested revision. No global publication.")


def bind(root, plan):
    from engine.local_mac import project_path
    if not plan.get("build") or plan["package"]["app"].get("rules", {}).get("schedule") != "equipment-v1":
        return
    require(plan.get("idea"), "schedule_brief_required")
    wid = plan["project_id"]
    spec = proposal(plan["package"]["app"], plan["idea"])
    if "initialise" in plan:
        init = plan["initialise"]
        from tools.workspace import provision
        init["payload"]["initial_requirements"] = spec["requirements"]
        init["scopes"] = provision.permission_scopes(init["payload"], root)
        require(init["scopes"], "invalid_project")
    else:
        p = project_path(root, wid)
        raw = n.safe_file(p, "backlog.json")
        require(raw == n.git(p, "show", plan["package"]["base"]+":backlog.json"), "project_backlog_changed")
        spec["backlog_sha256"] = n.sha(raw)
    plan["handoff"] = spec


def recheck(root, skill, payload, check):
    from engine.workflow import _input_payload
    from engine.dispatch import dispatch_tool
    namespace, name = skill.split(".")
    spec = json.loads((root/"skills"/namespace/(name+".json")).read_text())
    binding, = spec["bindings"]
    require(spec["status"] == "active" and spec["id"] == skill, "skill_changed")
    reply = dispatch_tool(dict(tool_id=binding["tool_id"], version=binding["tool_version"],
                               payload=_input_payload(binding, {}, payload), context={}),
                          permission_check=check, authorization_only=True)
    require(reply["status"] == "authorized", "permission_denied")
    return True


def consult(root, plan, state, authority, directory, receipts, *, replay=False):
    from engine.local_mac import project_path
    from tools.architecture import commission as architecture
    from tools.requirements import commission as requirements
    from tools.delivery import project_planning as planning

    spec = plan["handoff"]
    wid, sid = plan["project_id"], plan["session_id"]
    p = project_path(root, wid)
    def run(phase, role, skill, fields, scopes):
        payload = dict(workspace_id=wid, **fields)
        key = sid+":"+phase
        if not replay:
            emit(*PHASES[phase])
            n._save(directory/(phase+".started"), dict(phase=phase, goal=digest(plan)))
        require(scopes and authority(), "authority_changed")
        check = n.checker(root, plan, role, {k: [v] for k, v in scopes.items()}, authority)
        if not replay:
            result = n.execute_registered_skill(json.loads((root/"agents"/(role+".json")).read_text()),
                skill, payload, workflow_id=identity(plan)[1], permission_check=check,
                state_store=state, idempotency_key=key, max_attempts=1, time_limit_seconds=120, repo_root=root)
            require(result["status"] == "success", "handoff_denied:"+phase)
        rec, out = n.completed(state, key, "skill-"+skill.replace(".", "-"))
        require(rec.task["input"] == payload and rec.task["runtime_skill_owner"] == role
                and rec.task["runtime_parent_workflow_id"] == identity(plan)[1]
                and out["status"] == "ok" and authority() and recheck(root, skill, payload, check),
                "handoff_rejected:"+phase)
        receipts[phase] = dict(execution=rec.execution_id, input_sha256=digest(payload),
                               previous=digest(receipts), result=out)
        if not replay:
            n._save(directory/(phase+".done"), dict(execution=rec.execution_id, revision=digest(plan["package"])))
        return out

    base = dict(workspace_id=wid)
    criteria = run("criteria", "requirements", "requirements.define_acceptance",
                   dict(document=spec["requirements"]), requirements.scope_for(base, root, "match_criteria"))
    require(criteria["criteria"] == [dict(requirement_id="REQ-001", missing=False,
            criteria=spec["requirements"]["items"][0]["acceptance_criteria"])], "criteria_mismatch")
    api = run("interface", "architecture", "architecture.define_interfaces",
              dict(design=spec["design"]), architecture.scope_for(base, root, "generate_interface"))
    require(api["valid"] and api["contracts"][0]["contract"] ==
            spec["design"]["interfaces"][0]["contract"], "interface_mismatch")
    visual = run("language", "design", "design.define_language", dict(input=spec["visual"]),
                 exact_scope(dict(**base, input=spec["visual"]), "design.define_language", ["design.propose"]))
    require(visual["result"]["valid"], "palette_contrast_failed")
    raw = n.safe_file(p, "backlog.json")
    if "initialise" in plan:
        require(json.loads(raw) == plan["initialise"]["payload"]["initial_backlog"], "project_backlog_changed")
    else:
        require(n.sha(raw) == spec["backlog_sha256"], "project_backlog_changed")
    fields = dict(expected_revision=n.sha(raw))
    graph = run("dependencies", "delivery", "delivery.manage_plan", fields,
                planning.scope_for(dict(**base, **fields), root, "calculate_schedule"))
    require(graph["revision"] == n.sha(raw) and graph["data"]["dispatch_authorised"] is False
            and not graph["data"]["blockers"] and graph["data"]["layers"] == [["PRJ-001"]],
            "project_planning_requires_review")


def lesson(root, plan, state, authority, directory, receipts, replay):
    sid, wid = plan["session_id"], plan["project_id"]
    merged = receipts["merge_local"]["result"]
    require(receipts["check_local"]["result"]["checks"]["overlap_rejected"] is True,
            "missing_overlap_evidence")
    content = dict(id="equipment-overlap", category="local-regression",
                   summary="Retain the same-resource overlap rejection and the adjacent-slot control when changing a booking form.")
    payload = dict(workspace_id=wid, input=dict(lessons=[content]))
    scopes = exact_scope(payload, "knowledge.preview_lessons", ["knowledge.read"])
    require(scopes and authority(), "authority_changed")
    check = n.checker(root, plan, "knowledge", {k: [v] for k, v in scopes.items()}, authority)
    key = sid+":lesson"
    if not replay:
        emit(*PHASES["lesson"])
        n._save(directory/"lesson.started", dict(phase="lesson", goal=digest(plan)))
        result = n.execute_registered_skill(json.loads((root/"agents/knowledge.json").read_text()),
            "knowledge.capture", payload, workflow_id=identity(plan)[1], permission_check=check,
            state_store=state, idempotency_key=key, max_attempts=1, time_limit_seconds=120, repo_root=root)
        require(result["status"] == "success", "lesson_denied")
    rec, out = n.completed(state, key, "skill-knowledge-capture")
    require(rec.task["input"] == payload and rec.task["runtime_skill_owner"] == "knowledge"
            and rec.task["runtime_parent_workflow_id"] == identity(plan)[1]
            and out["status"] == "ok" and out["result"]["stored"] is False
            and recheck(root, "knowledge.capture", payload, check) and authority(), "lesson_mismatch")
    receipts["lesson"] = dict(execution=rec.execution_id, commit=merged["commit"],
                              evidence=digest(receipts), result=out["result"])
    if not replay:
        n._save(directory/"lesson.done", dict(execution=rec.execution_id, revision=digest(plan["package"])))


def checkpoint(root, wid, sid, owner):
    require(re.fullmatch("local-[0-9a-f]{16}", sid), "invalid_session")
    d = shared_state_root(root)/"plans"/sid
    require(d.resolve() == d, "invalid_plan_directory")
    plan = private_json(d/"goal.json")
    require(plan.get("handoff") and plan["owner"] == owner and plan["session_id"] == sid
            and plan["project_id"] == wid and not (d/"promotion.started").exists()
            and not (d/"receipts.json").exists(), "checkpoint_unavailable")
    review = private_json(d/"review.json")
    require(review["goal"] == digest(plan) and n.now() < n.datetime.fromisoformat(plan["expires_at"])
            and n.verify_checkout(root, plan["controller"]), "checkpoint_stale")
    store = n._approval_store(root)
    row = store.lookup(sid+"-owner")
    require(row and row["fingerprint"] == digest(plan) and not store.lookup(sid+"-stop")
            and not (d/"revoked.json").exists() and not (d/"revoked.json").is_symlink(),
            "checkpoint_revoked")
    return plan, review

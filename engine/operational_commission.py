"""Owner-only readiness and finite native Rig Build commissioning preview.

Uses existing David admission, model selection and registered session
preparer. Never grants, invokes a provider, or promotes a task.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import platform
import shutil
import stat
import sys

from engine.registry import ROOT, validate_registry
from engine.runtime_paths import shared_state_root
from engine.model_routing import Budget, load_machine_models, request_from_task, select_model
from engine.planning import load_planning_baseline, evaluate_definition_of_ready, validate_planning_baseline
from engine.dependency_queue import goal_candidates
from engine.backlog import flatten_items


def native_check(root, *, inventory_path=None):
    """Check only metadata. Authentication and actual sandbox operation need live proof."""
    from engine.candidate_isolation import provider_auth_home_ready
    from engine.platform_support import native_effects_supported
    root=Path(root).resolve(strict=True)
    config=json.loads((root/"config/providers.json").read_text())
    blockers=[]
    if not native_effects_supported() or platform.system()!="Darwin" or not Path("/usr/bin/sandbox-exec").is_file():
        blockers.append("macos_candidate_backend_required")
    provider=config.get("providers",{}).get("openai",{})
    transport=provider.get("transports",{}).get("cli",{})
    if not provider.get("enabled") or not transport.get("enabled"):
        blockers.append("native_subscription_cli_disabled")
    cli=shutil.which(transport.get("executable","codex"))
    if cli is None: blockers.append("configured_cli_unavailable")
    from engine.machine_policy import AUTH, host_reference
    from engine.candidate_isolation import check_protected_roots
    try:
        check_protected_roots(root, (shared_state_root(root),), authentication_home=host_reference(root, AUTH))
    except ValueError as exc:
        blockers.append(str(exc) if str(exc) in {"candidate_authentication_scope_invalid",
                        "candidate_isolation_scope_invalid"} else "candidate_configuration_invalid")
    if provider_auth_home_ready(host_reference(root,AUTH)) is None:
        blockers.append("dedicated_private_auth_home_required")
    models=()
    try:
        state=shared_state_root(root)
        path=Path(inventory_path) if inventory_path else state/"model-inventory.json"
        info=path.lstat()
        if (path.resolve(strict=True)!=path or not path.is_relative_to(state)
                or not stat.S_ISREG(info.st_mode) or not hasattr(os,"getuid")
                or info.st_uid!=os.getuid() or info.st_mode&0o077 or info.st_nlink!=1):
            raise ValueError("private_inventory_required")
        models=tuple(m for m in load_machine_models(json.loads(path.read_text()),config)
                     if m.provider=="openai" and m.transport=="cli" and m.billing=="subscription"
                     and m.available is True and m.authorised is True and "coding" in m.capabilities)
    except (OSError,ValueError,KeyError,TypeError):
        blockers.append("private_reviewed_machine_inventory_required")
    if not models:blockers.append("no_eligible_subscription_coding_model")
    return {"status":"preflight_ready" if not blockers else "blocked",
            "blockers":blockers,"logical_profiles":sorted({m.profile for m in models}),
            "live_provider_authentication":"unverified","native_acceptance":"pending",
            "provider_invocations":0},models


def eligible_tasks(source,milestone,requested=None):
    source=Path(source).resolve(strict=True)
    baseline=load_planning_baseline(source)
    if validate_planning_baseline(baseline,source):raise ValueError("planning_baseline_invalid")
    tasks={t["id"]:t for t in flatten_items(baseline.backlog)}
    ids=requested if requested is not None else [t["id"] for t in tasks.values() if t.get("milestone_ref")==milestone
                      and t.get("type")=="implementation" and t.get("dispatchable") is True and t.get("status") in {"proposed","ready"}]
    if len(ids)!=len(set(ids)) or any(i not in tasks for i in ids):raise ValueError("unknown_or_duplicate_story")
    # Do not pay to reimplement an externally published contribution whose
    # only remaining obligation is native reconciliation. Do not treat the
    # external publication as satisfying any native dependency either.
    reconcile={}
    for i in ids:
        if tasks[i].get("status") == "cancelled":
            reconcile[i]={"reason_code":"story_cancelled"}
            continue
        delivery=tasks[i].get("external_delivery")
        if isinstance(delivery,dict) and str(delivery.get("status","")).startswith("published") and delivery.get("merge_sha"):
            reconcile[i]={"reason_code":"external_delivery_requires_native_reconciliation","native_acceptance":"pending"}
    selected=[i for i in ids if i not in reconcile]
    readiness={i:evaluate_definition_of_ready(baseline,i,source) for i in selected}
    eligible,deferred=goal_candidates(dict(baseline.backlog),selected,readiness,milestone)
    return eligible,deferred,{**reconcile,**{i:asdict(r) for i,r in readiness.items() if i not in {t["id"] for t in eligible}}}


def route_stories(tasks,policy,models,*,input_tokens,output_tokens,seconds):
    budget=Budget(1,input_tokens,output_tokens,seconds,retries=0,cost_minor=0,allow_paid_api=False)
    if any(type(v) is not int or v<1 for v in (input_tokens,output_tokens,seconds)):
        raise ValueError("invalid_finite_budget")
    routes={}
    for task in tasks:
        request=request_from_task(task,agent_id="idris",operation="implement",required_capabilities=("coding",),
                    input_tokens=input_tokens,output_tokens=output_tokens,seconds=seconds)
        route=select_model(request,policy,models,budget)
        if route["decision"]!="execute" or route.get("approval_required"):
            raise ValueError("native_route_not_ready:"+task["id"]+":"+route["decision"])
        routes[task["id"]]=route
    return routes


_PUBLIC_READINESS_CODES = frozenset({"task_not_ready", "dependency_not_verified", "story_cancelled"})


def _public_story_blocker(detail):
    """Project only known admission codes, without copying readiness payloads."""
    fallback = {"reason_code": "task_not_ready"}
    if not isinstance(detail, dict):
        return fallback
    if detail.get("reason_code") == "external_delivery_requires_native_reconciliation":
        return {"reason_code": "external_delivery_requires_native_reconciliation",
                "native_acceptance": "pending"}
    candidates = [detail.get("reason_code"), detail.get("code")]
    for field in ("blockers", "reason_codes", "reasons"):
        entries = detail.get(field, ())
        if isinstance(entries, (list, tuple)):
            for entry in entries:
                if isinstance(entry, dict):
                    candidates.extend((entry.get("reason_code"), entry.get("code")))
                else:
                    candidates.append(entry)
    for code in candidates:
        if isinstance(code, str) and code in _PUBLIC_READINESS_CODES:
            return {"reason_code": code}
    return fallback


class _SelectionRejected(ValueError):
    """Carry only the public projection of an existing admission decision."""

    def __init__(self, requested, tasks, deferred, blocked):
        super().__init__("selected_stories_not_admissible")
        requested_ids = set(requested)
        admitted = {task["id"] for task in tasks}
        self.eligible = [story for story in requested if story in admitted]
        self.blocked_stories = {}
        self.deferred_dependencies = {}
        for story in requested:
            if story in blocked:
                self.blocked_stories[story] = _public_story_blocker(blocked[story])
            if isinstance(deferred, dict) and story in deferred:
                dependencies = deferred[story]
                if isinstance(dependencies, (list, tuple)):
                    self.deferred_dependencies[story] = [
                        dependency for dependency in dependencies
                        if isinstance(dependency, str) and dependency in requested_ids
                    ]


def prepare(root,source,workspace,trees,interpreter,*,milestone,task_ids,author_name,author_email,
            input_tokens,output_tokens,seconds,duration,max_context_bytes,inventory_path=None,standalone=False,remote=None):
    root=Path(root).resolve(strict=True)
    if validate_registry(root):raise ValueError("registry_invalid")
    readiness,models=native_check(root,inventory_path=inventory_path)
    if readiness["status"]!="preflight_ready":raise ValueError("commissioning_blocked:"+",".join(readiness["blockers"]))
    tasks,deferred,blocked=eligible_tasks(source,milestone,task_ids)
    if blocked or not tasks or len(tasks)!=len(task_ids):
        raise _SelectionRejected(task_ids, tasks, deferred, blocked)
    policy=json.loads((root/"config/model-routing.json").read_text())
    routing=route_stories(tasks,policy,models,input_tokens=input_tokens,output_tokens=output_tokens,seconds=seconds)
    from engine.session_prepare import preview,write_preview
    bundle=preview(root,source,workspace,trees,interpreter,milestone=milestone,task_ids=task_ids,routing=routing,
        duration=duration,author_name=author_name,author_email=author_email,max_context_bytes=max_context_bytes,
        standalone=standalone,remote=remote)
    folder=write_preview(bundle,root)
    return {"status":"preview_written","preview":str(folder/"preview.json"),"session":str(folder/"session.json"),
            "session_id":bundle["parent"]["session_id"],"approval_digest":bundle["parent_approval"]["envelope_fingerprint"],
            "tasks":bundle["parent"]["task_allowlist"],"deferred_dependencies":deferred,
            "approvals_issued":False,"provider_invocations":0,"native_acceptance":"pending"}


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__);subs=p.add_subparsers(dest="command",required=True)
    subs.add_parser("reconcile",help="show canonical commissioning and external delivery declarations, never change status")
    status=subs.add_parser("status");status.add_argument("--source",type=Path);status.add_argument("--milestone")
    status.add_argument("--inventory",type=Path)
    create=subs.add_parser("prepare")
    for name in ("source","workspace","trees","interpreter"):create.add_argument("--"+name,type=Path,required=True)
    create.add_argument("--milestone",required=True);create.add_argument("--task",action="append",required=True)
    for name in ("author-name","author-email"):create.add_argument("--"+name,required=True)
    for name in ("input-tokens","output-tokens","seconds","duration","max-context-bytes"):
        create.add_argument("--"+name,type=int,required=True)
    create.add_argument("--inventory",type=Path);mode=create.add_mutually_exclusive_group()
    mode.add_argument("--standalone",action="store_true");mode.add_argument("--remote")
    a=p.parse_args(argv)
    try:
        if a.command=="reconcile":
            from engine.commissioning_status import project
            value=project(ROOT)
        elif a.command=="status":
            value,_=native_check(ROOT,inventory_path=a.inventory)
            if (a.source is None)!=(a.milestone is None):raise ValueError("source_and_milestone_required_together")
            if a.source is not None:
                tasks,deferred,blocked=eligible_tasks(a.source,a.milestone)
                value.update(eligible=[t["id"] for t in tasks],deferred_dependencies=deferred,blocked_stories=blocked)
        else:
            value=prepare(ROOT,a.source,a.workspace,a.trees,a.interpreter,milestone=a.milestone,task_ids=a.task,
                     author_name=a.author_name,author_email=a.author_email,input_tokens=a.input_tokens,
                     output_tokens=a.output_tokens,seconds=a.seconds,duration=a.duration,
                     max_context_bytes=a.max_context_bytes,inventory_path=a.inventory,
                     standalone=a.standalone,remote=a.remote)
        print(json.dumps(value,indent=2))
        return 2 if value["status"]=="blocked" else 0
    except _SelectionRejected as exc:
        print(json.dumps({"status": "blocked", "reason_code": "selected_stories_not_admissible",
                          "blocked_stories": exc.blocked_stories, "eligible": exc.eligible,
                          "deferred_dependencies": exc.deferred_dependencies,
                          "provider_invocations": 0, "approvals_issued": False}))
        return 2
    except (OSError,ValueError,KeyError,TypeError,RuntimeError) as exc:
        print(json.dumps({"status":"blocked","reason_code":str(exc) if isinstance(exc,ValueError) else type(exc).__name__,
                          "provider_invocations":0,"approvals_issued":False}))
        return 2
if __name__=="__main__":raise SystemExit(main())

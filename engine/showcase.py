"""Owner-run disposable A–F contract rehearsals. Not native operational acceptance."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import platform
import subprocess
import sys
import time

from engine.ci_parallel import identity, checkout, report_nodes, junit_identity, git
from engine.registry import ROOT

# Fixed repository-owned node IDs: never accept arbitrary code, file paths or
# test expressions as an owner-console execution request.
SCENARIOS={
 "A":{"title":"New CSV reporting project","portable":["tests/test_adam_commission.py::TestAdamPortable::test_exact_rules_all_intents_and_no_access","tests/test_mary_commission.py::TestMaryPortable::test_structured_parse_and_free_text"],"native":["tests/test_adam_commission.py::TestAdamNative::test_registered_provision_and_replay_preserve_role_ownership","tests/test_adam_commission.py::TestAdamNative::test_exact_text_new_project_uses_no_ai_and_empty_proposed_records"],"live":"New disposable project using Adam; Mary clarifies ambiguous CSV column and aggregation requirements; real approvals and scoped grants."},
 "B":{"title":"Change a requirement","portable":["tests/test_mary_commission.py::TestMaryPortable::test_gaps_acceptance_and_exact_impact","tests/test_aharon_commission.py::TestAharonPortable::test_requirements_must_be_approved_complete_and_exact"],"native":["tests/test_mary_commission.py::TestMaryNative::test_analysis_no_write_and_explicit_revision_bound_change","tests/test_mary_commission.py::TestMaryNative::test_independent_approval_exact_revision","tests/test_aharon_commission.py::TestAharonNative::test_no_approval_stale_and_symlink_denied"],"live":"Change the CSV requirement; retain prior revision, reject conflicting constraints, obtain independent approval, refresh Aharon ADR and David trace."},
 "C":{"title":"Dependency bottleneck","portable":["tests/test_mary_commission.py::TestMaryPortable::test_exact_dependency_hold_only","tests/test_david_commission.py::TestDavidPortable::test_graph_and_manual_holds","tests/test_david_commission.py::TestDavidPortable::test_invalid_graphs_and_duplicate_ids"],"native":["tests/test_mary_commission.py::TestDavidReadiness::test_canonical_dependency_hold_vs_manual_hold","tests/test_david_commission.py::TestDavidNative::test_approved_append_and_exact_replay"],"live":"Independently verify a predecessor using existing lifecycle; release only dependency hold. Confirm manual/security hold remains."},
 "D":{"title":"Request to release","portable":["tests/test_project_integration.py::TestIntegrationPortable::test_contract_and_registered_dag","tests/test_project_integration.py::TestIntegrationPortable::test_mapped_candidate_and_archive_bytes","tests/test_project_integration.py::TestIntegrationPortable::test_permission_preview_never_executes"],"native":["tests/test_aharon_commission.py::TestAharonNative::test_registered_review_approve_and_david_handoff","tests/test_project_integration.py::TestIntegrationNative::test_all_roles_exact_scope_resume_and_revocation"],"live":"Run actual governed project candidate with deliberate failing test, correction, independent Noah/Solomon gates, Moshe release and Khwarizmi persisted lesson; project-native effect support pending."},
 "E":{"title":"Low-token repeat and CI","portable":["tests/test_ci_regression.py::TestCIRegression::test_exact_tree_environment_and_merge_parent_reuse","tests/test_operational_commission.py::TestOperationalPortable::test_route_from_scoped_task_zero_paid_fallback","tests/test_delivery_intelligence.py::TestDeliveryIntelligencePortable::test_submit_revalidates_exact_preview_no_provider_configuration"],"native":["tests/test_ci_parallel.py::TestParallelNative::test_real_pytest_isolated_workers_and_retained_retry","tests/test_adam_commission.py::TestAdamNative::test_unmatched_and_semantic_confirm_no_effect_and_usage_recorded"],"live":"Compare actual deterministic/authorised semantic requests, replay and measured usage; retain exact reviewed PR and smoke/full evidence."},
 "F":{"title":"Cross-platform boundaries","portable":["tests/test_adam_commission.py::TestAdamPortable::test_unsupported_native_effects_are_explicitly_blocked","tests/test_delivery_intelligence.py::TestDeliveryIntelligencePortable::test_scope_cannot_select_other_workspace_or_read_central","tests/test_delivery_intelligence.py::TestDeliveryIntelligencePortable::test_same_shell_two_modes_and_themes"],"native":["tests/test_remaining_commission.py::TestRemainingNative::test_sarratum"],"live":"Run supported lanes on Mac/Linux; Windows portable does not certify native candidate execution. Actual machine UAT and visual evidence separate."}
}

def selection(ids,portable):
    if not ids or len(set(ids))!=len(ids) or any(i not in SCENARIOS for i in ids):raise ValueError("unknown_or_duplicate_scenario")
    if not portable and platform.system()=="Windows":raise ValueError("windows_native_rehearsal_not_supported")
    return list(dict.fromkeys(n for i in ids for n in SCENARIOS[i]["portable"]+([] if portable else SCENARIOS[i]["native"])))

def run(root,ids,work,*,portable):
    nodes=selection(ids,portable)
    root=Path(root).resolve(strict=True);work=Path(work).absolute()
    if work.resolve()!=work or work.is_relative_to(root) or any((p/".git").exists() for p in work.parents):
        raise ValueError("disposable_external_work_dir_required")
    before=identity(root)
    work.mkdir(mode=0o700,parents=False,exist_ok=False)
    started=time.monotonic()
    result={"status":"blocked","scenario_ids":ids,"source":{"commit":before["commit"],"tree":before["tree"]},
            "platform":platform.system(),"mode":"portable_fixture" if portable else "contract_fixture",
            "native_acceptance":"pending","provider_invocations":"not measured; fixture adapters only; no live provider requested",
            "expected_count":len(nodes)}
    try:
        source,env=checkout(root,work,before["commit"],before["tree"])
        xml=work/"junit.xml"
        with (work/"pytest.log").open("w",encoding="utf-8") as log:
            p=subprocess.run([sys.executable,"-B","-m","pytest","-q",f"--junitxml={xml}",*nodes],
                    cwd=source,env=env,stdout=log,stderr=subprocess.STDOUT,timeout=1800)
        if p.returncode:result.update(status="rehearsal_failed",exit_code=p.returncode)
        else:
            summary=report_nodes(xml,[junit_identity(n) for n in nodes])
            if identity(root)!=before or git(source,"status","--porcelain","--untracked-files=no"):raise ValueError("source_changed")
            result.update(status="rehearsal_passed",report=summary)
    except (OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError) as exc:
        result.update(status="blocked",reason_code=type(exc).__name__)
    finally:
        result["wall_seconds"]=round(time.monotonic()-started,2)
        (work/"rehearsal.json").write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")
    return result

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="command",required=True)
    sub.add_parser("list")
    r=sub.add_parser("run");r.add_argument("--scenario",action="append",choices=[*SCENARIOS,"all"],required=True)
    r.add_argument("--work-dir",type=Path,required=True);r.add_argument("--portable",action="store_true")
    a=parser.parse_args(argv)
    if a.command=="list":
        print(json.dumps({i:{"title":v["title"],"live":v["live"],"portable_cases":len(v["portable"]),"contract_cases":len(v["portable"])+len(v["native"]),"native_acceptance":"pending"} for i,v in SCENARIOS.items()},indent=2));return 0
    ids=list(SCENARIOS) if a.scenario==["all"] else a.scenario
    try:result=run(ROOT,ids,a.work_dir,portable=a.portable or platform.system()=="Windows")
    except (OSError,ValueError,TypeError,KeyError) as exc:
        result={"status":"blocked","reason_code":type(exc).__name__,"native_acceptance":"pending"}
    print(json.dumps(result,indent=2))
    return 0 if result["status"]=="rehearsal_passed" else 2
if __name__=="__main__":raise SystemExit(main())

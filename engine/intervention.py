"""Read-only incident triage. Never replay an unconfirmed effect."""
import re

PHASES = {
    "provision": ("Adam", "Verify workspace allocation, permissions and the provisioning receipt."),
    "baseline": ("Idris", "Compare the generated scaffold, the index and the project's initial commit."),
    "criteria": ("Mary", "Review the proposed requirements and matching criteria."),
    "interface": ("Aharon", "Check the supplied form and interface contract."),
    "language": ("Sarratum", "Check header colours and contrast."),
    "dependencies": ("David", "Review the pinned backlog, outstanding dependencies and manual holds."),
    "lesson": ("Khwarizmi", "Review the lesson receipt and scoped knowledge access."),
    "candidate_check": ("Noah", "Identify the failing assertion and compare its expected result with the brief."),
    "merge_local": ("Idris", "Compare branch tips and integration receipts before proposing a conflict resolution."),
    "check_local": ("Noah", "Compare the integrated files with candidate evidence and isolate failing checks."),
    "assess_local": ("Solomon", "Identify missing evidence or contract violations. Do not issue approval in chat."),
    "promote_local": ("Moshe", "Check active database generation and release receipt before retrying activation."),
    "rollback_local": ("Moshe", "Check current and previous database generations before further changes."),
    "login_local": ("Moshe", "Verify listener identity, login service receipt and health before reinstalling."),
    "advance_main": ("Idris", "Compare HEAD, reviewed integration commit and dirty paths. Do not force merge."),
}
# Only finite classifications leave the private execution store.
CODES = {"receipt_mismatch","permission_denied","test_evidence_mismatch","integration_evidence_mismatch",
         "controller_changed_or_expired","branch_changed","release_changed","application_hidden_files",
         "check_project_main_after_activation","invalid_project","approval_required","timeout",
         "session_known_budget_overrun","provider_or_budget_blocked","tool_business_outcome_unsuccessful"}


def classify(error):
    return next((x for x in str(error).split(":") if x in CODES), "unclassified")


def review(run):
    if run["complete"]:
        return None
    pending = [s for s in run["steps"] if not s.get("execution")]
    phase = pending[0]["phase"] if pending else "reconcile"
    if phase not in PHASES:
        phase = "reconcile"
    agent, advice = PHASES.get(phase, ("David", "Reconcile goal, branch and release receipts before continuing."))
    code = classify(pending[0].get("failure","")) if pending else "unclassified"
    if code in ("permission_denied","approval_required","controller_changed_or_expired"):
        advice = "Review the exact authority and controller revision with the owner. No permission escalation."
    elif code in ("provider_or_budget_blocked","session_known_budget_overrun"):
        advice = "Reconcile charged usage and pending effects before requesting any new provider allowance."
    return dict(agent=agent,phase=phase,code=code,advice=advice,automatic_retry=False,
                state="recorded_failure" if pending and pending[0].get("failure") else "unconfirmed")


def diagnostic(run):
    item = review(run)
    if not item or not re.fullmatch("local-[0-9a-f]{16}",run["session"]):
        raise ValueError("no_open_incident")
    confirmed = [s["phase"] for s in run["steps"] if s.get("execution") and s["phase"] in PHASES]
    return ("@"+item["agent"]+" Investigate local delivery "+run["session"]+". "
            "Recorded steps: "+(", ".join(confirmed) or "none")+". "
            "Checkpoint: "+item["phase"]+" ("+item["state"]+", "+item["code"]+"). "
            +item["advice"]+" Use relevant verified lessons if available. Distinguish observed evidence "
            "from hypotheses. Propose the smallest safe read-only checks, corrective owner, tests, "
            "rollback and approval needs. Never assume an unconfirmed action had no effect.")


def native_diagnostic(checkpoint):
    """Build a minimised owner draft without including tool output or session secrets."""
    if checkpoint.get("status") not in {"blocked","interrupted","failed","reconciliation_required"}:
        raise ValueError("no_open_incident")
    task=checkpoint.get("active_task_id")
    if not isinstance(task,str) or not re.fullmatch(r"RIG-[0-9]{4,8}(?:\.[0-9]{1,5})?",task):
        raise ValueError("not_a_rig_task")
    failure=checkpoint.get("failure")
    if not isinstance(failure,dict):
        failure={}
    stage=failure.get("stage")
    stages={"quality":"Solomon","implementation":"Idris","testing":"Noah","merge":"Moshe",
            "integration":"Moshe","release":"Moshe","acceptance":"Solomon","planning":"David"}
    reason=str(checkpoint.get("reason_code")).split(":")[0]
    gates={"independent_quality_approval_required":"quality","exact_merge_approval_required":"merge",
           "independent_whole_task_acceptance_required":"acceptance","merge_not_successful":"merge",
           "implementation_no_changes":"implementation","testing_not_successful":"testing"}
    if not isinstance(stage,str) or stage not in stages:
        stage=gates.get(reason,"coordination")
    agent=stages.get(stage,"David")
    code=reason if reason in gates else classify(reason)
    cause=classify(failure.get("cause_code"))
    hold=("Independent decision required. Preserve the gate." if reason.endswith("_approval_required")
          else "Reconcile existing receipts and outstanding effects first.")
    return dict(provider_invocations=0,automatic_retry=False,agent=agent,
                draft=f"@{agent} Investigate {task}. Stage: {stage}. Recorded reason: {code}. "
                      f"Cause: {cause}. {hold} Identify missing evidence, responsible agent, "
                      "minimal read-only checks and safe recovery options. Give advice only. "
                      "Do not infer approval, rerun a provider, or assume a failed action had no effect.")

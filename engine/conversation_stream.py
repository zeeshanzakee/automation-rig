"""Authenticated POST event streams for the owner console. No secrets in URLs."""
import asyncio
import json
import re
from starlette.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool
from engine.conversation import REPORT, emit

SAFE=re.compile(r"(?:clarify_[a-z0-9_]{1,80}|overlap_requires_resolution|invalid_thread_name|"
                r"new_workspace_required|application_main_required|project_provision_stopped|scaffold_changed|"
                r"check_project_main_after_activation|application_hidden_files|unknown_specialist|conversation_busy|chat_route_unavailable|sol_route_unavailable|private_state_required|"
                r"unsafe_or_empty_message|invalid_note|invalid_workspace|turn_budget_exhausted|"
                r"chat_source_changed|sources_changed_review_again|expired_or_revoked|"
                r"previous_turn_incomplete|turn_already_reserved|invalid_answer|unknown_citation|"
                r"narrow_source_request|criteria_index_out_of_range|source_unavailable_check_id_or_ref|"
                r"chat_source_denied|request_at_most_four_sources|chat_snapshot_too_large|invalid_chat_document|"
                r"checkpoint_unavailable|checkpoint_stale|checkpoint_revoked|invalid_session|handoff_denied|"
                r"review_evidence_mismatch|integration_ref_changed|project_planning_requires_review|"
                r"handoff_rejected|permission_denied|lesson_denied|project_backlog_changed|"
                r"message_too_large|provider_or_budget_blocked|goal_changed|preview_changed|"
                r"clean_project_main_required|clean_controller_required|expired_local_ticket|"
                r"invalid_local_options|independent_project_required|goal_already_started_check_status|"
                r"already_active|integrate_previous_release_first|login_service_already_installed_or_linked|"
                r"no_definition_changes|release_changed|branch_changed|destructive_schema_change|"
                r"field_removal_requires_migration|rebase_thread_required|invalid_thread|"
                r"test_evidence_mismatch|integration_evidence_mismatch|migration_rejected_record_[0-9]+)")


def safe_reason(exc):
    if isinstance(exc,FileNotFoundError):
        return "workspace_or_plan_missing"
    if isinstance(exc,ValueError):
        for part in str(exc).split(":")[:2]:
            if SAFE.fullmatch(part):
                return part
    return "control_stopped_check_evidence"


def stream(root,action,body,runner):
    async def events():
        loop=asyncio.get_running_loop()
        channel=asyncio.Queue()
        def execute():
            def push(row):
                loop.call_soon_threadsafe(channel.put_nowait,row)
            token=REPORT.set(lambda data:push(("progress",data)))
            try:
                emit("Adam" if action=="chat-send" else "David","Checking request")
                push(("result",runner(root,action,body)))
            except Exception as exc:
                push(("blocked",{"detail":safe_reason(exc)}))
            finally:
                REPORT.reset(token)
        # An interrupted reader must not restart a dispatched operation.
        task=asyncio.create_task(run_in_threadpool(execute))
        try:
            while True:
                try:
                    kind,data=await asyncio.wait_for(channel.get(),8)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                yield "event: "+kind+"\ndata: "+json.dumps(data,separators=(",",":"))+"\n\n"
                if kind!="progress":
                    break
        finally:
            await asyncio.shield(task)
    return StreamingResponse(events(),media_type="text/event-stream",
                             headers={"Cache-Control":"no-store","X-Accel-Buffering":"no"})

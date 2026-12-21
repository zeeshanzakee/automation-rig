"""Registered structured operations, scoped to an explicitly prepared host call.

No provider construction, credentials, route override or filesystem access is
accepted from a tool payload. The existing gateway owns invocation/accounting.
The live agent host must bind a reviewed request, route and gateway explicitly;
without that binding these tools fail closed.
"""
from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
from typing import Mapping

from engine.ai_gateway import AIGateway, GatewayResult, _canonical_bytes, structured_host_context

_PERMISSIONS = ("ai.invoke", "network.external", "process.execute", "telemetry.publish", "approval.read")


def _digest(payload):
    return sha256(_canonical_bytes(payload)).hexdigest()


def permission_scopes(payload, permissions):
    try:
        identity = {k: payload[k] for k in ("execution_id", "task_id", "workspace_id", "workflow_id",
                                             "provider", "model", "transport", "operation", "agent_id")}
        if any(not isinstance(v, str) or not v or "*" in v for v in identity.values()):
            return None
        identity["request_sha256"] = _digest(payload)
        kinds = {"ai.invoke": "provider_invocation", "network.external": "provider_network",
                 "process.execute": "provider_process", "telemetry.publish": "central_usage",
                 "approval.read": "provider_approval"}
        return {p: {**identity, "resource": kinds[p]} for p in permissions
                if p != "process.execute" or payload["transport"] == "cli"}
    except (TypeError, ValueError, KeyError):
        return None


@contextmanager
def prepared_structured_call(gateway: AIGateway, payload: Mapping, routing_decision: Mapping):
    """Host-only lease for one exact prepared request; never a runtime grant."""
    token = structured_host_context.set((gateway, _digest(payload), deepcopy(dict(routing_decision))))
    try:
        yield
    finally:
        structured_host_context.reset(token)


def _run(operation, payload, context):
    def denied(code):
        return GatewayResult("denied", reason_code=code, execution_id=payload.get("execution_id")).as_dict()

    host = structured_host_context.get()
    if host is None or payload.get("operation") != operation:
        return denied("structured_host_not_prepared")
    gateway, expected, decision = host
    try:
        if _digest(payload) != expected:
            return denied("structured_request_changed")
        scopes = permission_scopes(payload, _PERMISSIONS)
        check = context.get("_trusted_permission_check")
        if scopes is None or not callable(check) or scopes != context.get("_trusted_permission_scopes"):
            return denied("structured_permission_unavailable")
        for permission, scope in scopes.items():
            result = check(permission, scope)
            if not result.allowed or result.reason_code != "allowed":
                return denied("permission_denied")
    except Exception:
        return denied("structured_permission_unavailable")
    return gateway.invoke_structured(payload, routing_decision=decision).as_dict()


def interpret(payload, context):
    return _run("interpret", payload, context)


def generate(payload, context):
    return _run("generate_structured", payload, context)

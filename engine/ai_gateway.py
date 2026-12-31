"""Provider-neutral, permission-gated AI invocation boundary.

The gateway has no provider discovery or network implementation. Callers supply
the verified provider capability and adapter; an unknown or disabled provider
is denied. Every actual adapter call requires human approval and both approved
AI permissions. Provider and accounting failures are returned as structured
failures; unknown usage remains null.
"""

from __future__ import annotations

from copy import deepcopy
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
import threading
import time
import sqlite3
from typing import Any, Callable, Mapping, Protocol

from jsonschema import Draft202012Validator
from referencing import Registry

import json
import hashlib
import uuid
from engine.budgets import BudgetStoreError, DurableBudgetStore, session_budget_context

_ROOT = Path(__file__).resolve().parents[1]
_INVOCATION_SCHEMA = json.loads((_ROOT / "contracts/ai-invocation.v1.schema.json").read_text())
Draft202012Validator.check_schema(_INVOCATION_SCHEMA)
_INVOCATION_VALIDATOR = Draft202012Validator(_INVOCATION_SCHEMA)
_CODING_TASK_SLOT = threading.BoundedSemaphore(1)
structured_host_context = ContextVar("structured_ai_host", default=None)
_STRUCTURED_OPERATIONS = frozenset({"interpret", "generate_structured"})


def _canonical_bytes(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def payload_metrics(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Local serialized sizes only; never provider tokens or billing estimates."""
    encoded = _canonical_bytes(payload)
    return {"payload_sha256": hashlib.sha256(encoded).hexdigest(),
            "local_payload_bytes": len(encoded),
            "local_schema_bytes": len(_canonical_bytes(payload["output_schema"])),
            "local_token_estimate": (len(encoded) + 3) // 4,
            "local_estimate_method": "canonical_json_utf8_bytes_div4_ceil"}



@dataclass(frozen=True)
class GatewayResult:
    status: str
    output: Mapping[str, Any] | None = None
    reason_code: str | None = None
    usage: Mapping[str, int | None] | None = None
    execution_id: str | None = None
    invocation_count: int = 0
    provider_completed: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "output": dict(self.output) if self.output is not None else None,
            "reason_code": self.reason_code,
            "usage": dict(self.usage) if self.usage is not None else None,
            "execution_id": self.execution_id,
            "invocation_count": self.invocation_count,
        }


class AIGateway:
    """Execute bounded requests through explicitly supplied trusted adapters."""

    def __init__(
        self,
        *,
        capabilities: Mapping[str, Mapping[str, Any]],
        adapters: Mapping[str, ProviderAdapter],
        permission_check: Callable[[str, Mapping[str, Any]], bool],
        approval_check: Callable[[str, Mapping[str, Any]], bool],
        usage_recorder: Callable[[Mapping[str, Any]], bool],
        cancellation_check: Callable[[str], bool] | None = None,
        durable_budget_store: DurableBudgetStore | None = None,
    ) -> None:
        self._capabilities = deepcopy(dict(capabilities))
        self._adapters = dict(adapters)
        self._permission_check = permission_check
        self._approval_check = approval_check
        self._usage_recorder = usage_recorder
        self._cancellation_check = cancellation_check or (lambda _token: False)
        self._counts: dict[str, int] = {}
        self._budgets: dict[str, tuple[int, int, int, float, int, int | None]] = {}
        self._spent: dict[str, list[int]] = {}
        self._network_requests: dict[str, int] = {}
        self._blocked: set[str] = set()
        self._started: dict[str, float] = {}
        self._lock = threading.Lock()
        self._coding_slot = _CODING_TASK_SLOT
        self._durable_budget_store = durable_budget_store
        self._gateway_id = uuid.uuid4().hex

    def structured_contract_matches(self, provider: str, model: str, operation: str, transport: str,
                                    input_schema: Mapping, output_schema: Mapping, *, require_durable: bool=False) -> bool:
        """Read-only exact capability/contract check for a trusted role host."""
        if require_durable and self._durable_budget_store is None:
            return False
        try:
            capability = self._capabilities[provider]["models"][model]["structured_operations"][operation]
            # Inline operation contracts may omit the registry identity metadata.
            def shape(schema):
                return {k: v for k, v in schema.items() if k not in {"$schema", "$id", "title"}}
            return (capability["transport"] == transport and
                    shape(capability["input_schema"]) == shape(input_schema) and
                    shape(capability["output_schema"]) == shape(output_schema))
        except (KeyError, TypeError, AttributeError):
            return False

    def invoke_local_intent(self, **request) -> GatewayResult:
        """Fixed MiniLM adapter, bounded by a reserved Adam chat turn."""
        from engine.local_intent import invoke
        return invoke(self, **request)

    def invoke(self, request: object) -> GatewayResult:
        # Existing coding entrypoint cannot silently switch to structured AI.
        if isinstance(request, Mapping) and request.get("operation") in ("interpret", "generate_structured"):
            return GatewayResult("denied", reason_code="trusted_structured_route_required")
        return self._invoke_authorized(request)

    def invoke_structured(self, request: object, *, routing_decision: Mapping[str, Any]) -> GatewayResult:
        """Trusted host entrypoint. A routing recommendation is NOT a grant.

        The host supplies a decision from select_model and provider-specific
        operation contracts from its verified configuration, never model output.
        Every invocation retains independent exact approval, permission, budget
        and accounting checks. No retry or fallback is executed automatically.
        """
        if not isinstance(request, Mapping) or not _INVOCATION_VALIDATOR.is_valid(request):
            return GatewayResult("rejected", reason_code="invalid_request")
        if request.get("operation") not in _STRUCTURED_OPERATIONS:
            return GatewayResult("rejected", reason_code="structured_operation_required")
        if not isinstance(routing_decision, Mapping):
            return GatewayResult("denied", reason_code="trusted_structured_route_required")
        selected = routing_decision.get("selected")
        limits = routing_decision.get("invocation_budget")
        if (routing_decision.get("decision") not in {"execute", "retry_same_model"}
                or routing_decision.get("approval_required") is not False
                or routing_decision.get("task_id") != request["task_id"]
                or routing_decision.get("agent_id") != request["agent_id"]
                or routing_decision.get("operation") != request["operation"]
                or not isinstance(selected, Mapping) or not isinstance(limits, Mapping)
                or any(selected.get(k) != request[k] for k in ("provider", "model", "transport"))
                or any(selected.get(k) is not True for k in ("available", "authorised"))
                or not isinstance(selected.get("capabilities"), (list, tuple))
                or request["operation"] not in selected["capabilities"]
                or selected.get("billing") != ("subscription" if request["transport"] == "cli" else "metered")
                or any(type(limits.get(k)) not in (int, float) or request["budget"][k] > limits[k]
                       for k in ("max_input_tokens", "max_output_tokens", "timeout_seconds"))):
            return GatewayResult("denied", reason_code="structured_route_not_executable")
        # Copy so a caller cannot modify the reviewed request during dispatch.
        return self._invoke_authorized(deepcopy(dict(request)))

    def _invoke_authorized(self, request: object) -> GatewayResult:
        session = session_budget_context.get()
        if session is None:
            return self._invoke_with_execution_budget(request)
        if not isinstance(request, Mapping) or not _INVOCATION_VALIDATOR.is_valid(request):
            return GatewayResult('denied', reason_code='session_provider_request_invalid')
        # A subscription operating envelope cannot silently become a paid route.
        if request.get('transport') != 'cli':
            return GatewayResult('denied', reason_code='session_paid_fallback_prohibited')
        store, session_id = session
        execution_id = request['execution_id']
        key = 'provider:' + execution_id
        budget = request['budget']
        try:
            reserved = store.reserve_session_effect(session_id, key, invocations=1,
                input_tokens=budget['max_input_tokens'], output_tokens=budget['max_output_tokens'])
            if reserved['reused']:
                return GatewayResult('denied', reason_code='session_provider_replay_requires_reconciliation', execution_id=execution_id)
        except BudgetStoreError as error:
            return GatewayResult('denied', reason_code=str(error), execution_id=execution_id)
        try:
            result = self._invoke_with_execution_budget(request)
            usage = result.usage if isinstance(result.usage, Mapping) else {}
            attempted = result.invocation_count > 0
            # Subscription telemetry can have no monetary amount. The verified
            # CLI-only subscription route has zero *metered API* exposure, not
            # zero actual subscription cost. Preserve the latter as unknown.
            subscription_no_metered_charge = (
                attempted and (result.status == 'succeeded' or result.provider_completed)
                and usage.get('billing_type') == 'subscription'
                and usage.get('cost_amount') is None
                and usage.get('cost_currency') is None)
            store.settle_session_effect(session_id,key,
                input_tokens=usage.get('input_tokens') if attempted else 0,
                output_tokens=usage.get('output_tokens') if attempted else 0,
                cost_microusd=None if attempted else 0,
                ambiguous=attempted and result.status != 'succeeded' and not result.provider_completed,
                subscription_no_metered_charge=subscription_no_metered_charge)
            # The provider may have succeeded despite exceeding the soft CLI
            # reservation. Its actuals are durable, but its proposal is not
            # authorized for application or for another invocation.
            view=store.session_snapshot(session_id)
            if view['accounting_state']=='known_overrun':
                return GatewayResult('failed', reason_code='session_known_budget_overrun',
                    usage=result.usage, execution_id=execution_id, invocation_count=result.invocation_count)
            if view['accounting_state']=='unknown' and result.status=='succeeded':
                return GatewayResult('failed',reason_code='session_accounting_reconciliation_required',
                    usage=result.usage,execution_id=execution_id,invocation_count=result.invocation_count)
            return result
        except Exception:
            try:store.settle_session_effect(session_id,key,input_tokens=None,output_tokens=None,cost_microusd=None,ambiguous=True)
            except BudgetStoreError:pass  # Settled actuals are never overwritten.
            return GatewayResult('failed', reason_code='session_provider_reconciliation_required', execution_id=execution_id)

    def _invoke_with_execution_budget(self, request: object) -> GatewayResult:
        execution_id = request.get("execution_id") if isinstance(request, Mapping) else None
        budget = request.get("budget") if isinstance(request, Mapping) else None
        durable = self._durable_budget_store
        lease_acquired = False
        if durable is not None and isinstance(execution_id, str) and isinstance(budget, Mapping):
            if not self._coding_slot.acquire(blocking=False):
                return GatewayResult("denied", reason_code="concurrency_limit", execution_id=execution_id)
            try:
                durable.acquire_lease(execution_id)
                lease_acquired = True
                snapshot = durable.begin(execution_id, dict(budget))
            except BudgetStoreError as error:
                if lease_acquired:
                    durable.release_lease(execution_id)
                self._coding_slot.release()
                return GatewayResult("denied", reason_code=str(error), execution_id=execution_id)
            except Exception:
                if lease_acquired:
                    durable.release_lease(execution_id)
                self._coding_slot.release()
                return GatewayResult("failed", reason_code="durable_budget_store_unavailable", execution_id=execution_id)
            with self._lock:
                self._counts[execution_id] = snapshot["generation_attempts"]
                self._spent[execution_id] = [snapshot["input_reserved"], snapshot["output_spent"]]
                self._network_requests[execution_id] = snapshot["network_requests"]
                elapsed = max(0.0, time.time() - snapshot["started_at"])
                self._started[execution_id] = time.monotonic() - elapsed
            try:
                result = self._invoke(request)
                is_subscription_cli = (isinstance(request, Mapping)
                    and request.get("transport") == "cli"
                    and isinstance(result.usage, Mapping)
                    and result.usage.get("billing_type") == "subscription")
                if (result.status == "succeeded" or result.provider_completed) and is_subscription_cli:
                    if not durable.settle_subscription(
                            execution_id,
                            input_tokens=result.usage.get("input_tokens"),
                            output_tokens=result.usage.get("output_tokens")):
                        durable.block(execution_id)
                        return GatewayResult("failed", reason_code="durable_budget_settlement_failed",
                                             usage=result.usage, execution_id=execution_id,
                                             invocation_count=result.invocation_count)
                elif result.status == "succeeded" and result.usage is not None and isinstance(result.usage.get("output_tokens"), int):
                    if not durable.settle(execution_id, int(result.usage["output_tokens"])):
                        durable.block(execution_id)
                        return GatewayResult("failed", reason_code="durable_budget_settlement_failed",
                                             usage=result.usage, execution_id=execution_id,
                                             invocation_count=result.invocation_count)
                elif (result.invocation_count > 0 or result.reason_code in {
                    "input_token_count_unavailable", "input_token_count_invalid",
                }):
                    durable.block(execution_id)
                return result
            except Exception:
                durable.block(execution_id)
                return GatewayResult("failed", reason_code="durable_budget_execution_failed", execution_id=execution_id)
            finally:
                durable.release_lease(execution_id)
                self._coding_slot.release()
        if not self._coding_slot.acquire(blocking=False):
            return GatewayResult("denied", reason_code="concurrency_limit")
        try:
            return self._invoke(request)
        finally:
            self._coding_slot.release()

    def _invoke(self, request: object) -> GatewayResult:
        if not isinstance(request, Mapping):
            return GatewayResult("rejected", reason_code="invalid_request")
        errors = sorted(_INVOCATION_VALIDATOR.iter_errors(request), key=lambda e: tuple(str(p) for p in e.path))
        if errors:
            missing_reason = any(list(error.path) == ["reason"] for error in errors)
            return GatewayResult("rejected", reason_code="reason_required" if missing_reason else "invalid_request",
                                 execution_id=request.get("execution_id") if isinstance(request.get("execution_id"), str) else None)

        execution_id = request["execution_id"]
        if not request["reason"].strip():
            return GatewayResult("rejected", reason_code="reason_required", execution_id=execution_id)
        operation = request.get("operation", "execute_coding_task")
        structured = operation in _STRUCTURED_OPERATIONS
        provider = request["provider"]
        capability = self._capabilities.get(provider)
        adapter = self._adapters.get(provider)
        if not isinstance(capability, Mapping) or capability.get("enabled") is not True or adapter is None:
            return GatewayResult("denied", reason_code="provider_unavailable", execution_id=execution_id)
        models = capability.get("models")
        if not isinstance(models, Mapping) or request["model"] not in models:
            return GatewayResult("denied", reason_code="model_unavailable", execution_id=execution_id)

        budget = request["budget"]
        budget_key = (budget["max_invocations"], budget["max_input_tokens"], budget["max_output_tokens"],
                      float(budget["timeout_seconds"]), budget["max_retries"],
                      budget.get("max_local_context_bytes"))
        with self._lock:
            if execution_id in self._blocked:
                return GatewayResult("denied", reason_code="budget_reconciliation_required", execution_id=execution_id,
                                     invocation_count=self._counts.get(execution_id, 0))
            existing_budget = self._budgets.get(execution_id)
            if existing_budget is not None and existing_budget != budget_key:
                return GatewayResult("denied", reason_code="budget_mutation", execution_id=execution_id,
                                     invocation_count=self._counts.get(execution_id, 0))
            self._budgets.setdefault(execution_id, budget_key)
            self._spent.setdefault(execution_id, [0, 0])
            self._network_requests.setdefault(execution_id, 0)
            self._started.setdefault(execution_id, time.monotonic())
            elapsed = time.monotonic() - self._started[execution_id]
            if elapsed >= budget["timeout_seconds"]:
                self._blocked.add(execution_id)
                return GatewayResult("denied", reason_code="task_duration_exhausted", execution_id=execution_id,
                                     invocation_count=self._counts.get(execution_id, 0))
            current_count = self._counts.get(execution_id, 0)
            if current_count >= budget["max_invocations"]:
                return GatewayResult("denied", reason_code="invocation_budget_exhausted", execution_id=execution_id,
                                     invocation_count=current_count)

        model_capability = models[request["model"]]
        if not isinstance(model_capability, Mapping):
            return GatewayResult("denied", reason_code="model_unavailable", execution_id=execution_id)
        billing_type = model_capability.get("billing_type", "unknown")
        if billing_type not in {"metered", "subscription", "unknown"}:
            return GatewayResult("denied", reason_code="billing_type_unavailable", execution_id=execution_id)
        is_subscription_cli = request.get("transport") == "cli" and billing_type == "subscription"
        if request.get("transport", "api") == "cli" and not is_subscription_cli:
            return GatewayResult("denied", reason_code="cli_billing_policy_unavailable", execution_id=execution_id)
        if budget["timeout_seconds"] > model_capability.get("max_timeout_seconds", 0):
            return GatewayResult("denied", reason_code="timeout_exceeds_capability", execution_id=execution_id)
        if budget["max_output_tokens"] > model_capability.get("max_output_tokens", 0):
            return GatewayResult("denied", reason_code="output_budget_exceeds_capability", execution_id=execution_id)
        if not is_subscription_cli and budget["max_input_tokens"] > model_capability.get("max_input_tokens", 0):
            return GatewayResult("denied", reason_code="input_budget_exceeds_capability", execution_id=execution_id)

        contracts = model_capability
        if structured:
            operations = model_capability.get("structured_operations", {})
            contracts = operations.get(operation) if isinstance(operations, Mapping) else None
            if (not isinstance(contracts, Mapping) or contracts.get("transport") != request["transport"]
                    or (request["transport"] == "api" and billing_type != "metered")):
                return GatewayResult("denied", reason_code="structured_capability_unavailable",
                                     execution_id=execution_id, invocation_count=current_count)
        input_schema = contracts.get("input_schema")
        output_schema = contracts.get("output_schema")
        if not isinstance(input_schema, Mapping) or not isinstance(output_schema, Mapping):
            return GatewayResult("denied", reason_code="contract_unavailable", execution_id=execution_id,
                                 invocation_count=current_count)
        provider_payload = {"input": dict(request["input"]), "context_refs": list(request["context_refs"]),
                            "reason": request["reason"], "edit_scope": list(request["edit_scope"]),
                            "output_schema": output_schema}
        if structured:
            provider_payload["operation"] = operation
        try:
            metrics = payload_metrics(provider_payload)
            if structured:
                Draft202012Validator.check_schema(input_schema)
                Draft202012Validator.check_schema(output_schema)
                def verify_refs(value):
                    if isinstance(value, Mapping):
                        for k, v in value.items():
                            if k in {"$ref", "$dynamicRef"} and (not isinstance(v, str) or not v.startswith("#")):
                                raise ValueError("external_schema_reference")
                            verify_refs(v)
                    elif isinstance(value, list):
                        for v in value:
                            verify_refs(v)
                verify_refs(input_schema)
                verify_refs(output_schema)
        except Exception:
            return GatewayResult("rejected", reason_code="contract_or_payload_invalid",
                                 execution_id=execution_id, invocation_count=current_count)

        scope = {
            "execution_id": execution_id,
            "provider": provider,
            "model": request["model"],
            "transport": request.get("transport", "api"),
            "fallback_reason": request.get("fallback_reason"),
            "workflow_id": request["workflow_id"],
            "workspace_id": request["workspace_id"],
            "task_id": request["task_id"],
            "edit_scope": tuple(request["edit_scope"]),
            "context_refs": tuple((item["ref"], item["resource_scope"]) for item in request["context_refs"]),
        }
        if is_subscription_cli or structured:
            scope["budget"] = dict(budget)
        if structured:
            scope.update(operation=operation, agent_id=request["agent_id"], payload_sha256=metrics["payload_sha256"],
                         input_schema_sha256=hashlib.sha256(_canonical_bytes(input_schema)).hexdigest())
        try:
            approved = self._approval_check(request["approval_id"], scope)
            required_permissions = (["ai.invoke", "network.external", "telemetry.publish", "approval.read"]
                                    if structured else ["ai.execute_coding", "ai.invoke"])
            if is_subscription_cli:
                required_permissions.extend(["process.execute"] if structured else ["network.external", "process.execute"])
            authorized = all(self._permission_check(permission, scope) for permission in required_permissions)
        except Exception:
            approved = authorized = False
        if not approved:
            return GatewayResult("denied", reason_code="approval_required", execution_id=execution_id,
                                 invocation_count=current_count)
        if not authorized:
            return GatewayResult("denied", reason_code="permission_denied", execution_id=execution_id,
                                 invocation_count=current_count)

        try:
            input_valid = Draft202012Validator(input_schema, registry=Registry()).is_valid(request["input"])
        except Exception:
            input_valid = False
        if not input_valid:
            return GatewayResult("rejected", reason_code="input_contract_failed", execution_id=execution_id,
                                 invocation_count=current_count)
        try:
            if self._cancellation_check(request["cancellation_token"]):
                return GatewayResult("denied", reason_code="cancelled", execution_id=execution_id,
                                     invocation_count=current_count)
        except Exception:
            return GatewayResult("denied", reason_code="cancellation_check_failed", execution_id=execution_id,
                                 invocation_count=current_count)

        if is_subscription_cli:
            requested_context_limit = budget.get("max_local_context_bytes")
            configured_context_limit = model_capability.get("max_context_bytes")
            if (isinstance(requested_context_limit, bool) or not isinstance(requested_context_limit, int)
                    or requested_context_limit <= 0 or isinstance(configured_context_limit, bool)
                    or not isinstance(configured_context_limit, int) or configured_context_limit <= 0
                    or requested_context_limit > configured_context_limit):
                return GatewayResult("denied", reason_code="cli_context_limit_unavailable",
                                     execution_id=execution_id, invocation_count=current_count)
            context_bytes = metrics["local_payload_bytes"]
            # The actual Codex serialized stdin prompt is separately bounded;
            # adapter-specific framing is not counted as provider tokens.
            if callable(getattr(adapter, "local_prompt_bytes", None)):
                try:
                    metrics["local_prompt_bytes"] = adapter.local_prompt_bytes(provider_payload)
                    context_bytes = max(context_bytes, metrics["local_prompt_bytes"])
                    # Codex receives a private schema file in addition to
                    # serialized stdin on both coding and structured calls.
                    schema_file_bytes = len(json.dumps(output_schema, separators=(",", ":")).encode("utf-8"))
                    context_bytes = max(context_bytes, metrics["local_prompt_bytes"] + schema_file_bytes)
                except Exception:
                    return GatewayResult("rejected", reason_code="cli_prompt_invalid",
                                         execution_id=execution_id, invocation_count=current_count)
            if context_bytes > requested_context_limit:
                return GatewayResult("denied", reason_code="cli_local_context_limit_exceeded",
                                     execution_id=execution_id, invocation_count=current_count)
        with self._lock:
            current_count = self._counts.get(execution_id, 0)
            if current_count >= budget["max_invocations"]:
                return GatewayResult("denied", reason_code="invocation_budget_exhausted", execution_id=execution_id,
                                     invocation_count=current_count)
            network_count = self._network_requests.get(execution_id, 0)
            request_charge = 1 if is_subscription_cli else 2
            if network_count + request_charge > budget["max_invocations"] * 2:
                return GatewayResult("denied", reason_code="network_request_budget_exhausted", execution_id=execution_id,
                                     invocation_count=current_count)
            self._network_requests[execution_id] = network_count + (0 if is_subscription_cli else 1)
            remaining_time = max(0.001, budget["timeout_seconds"] - elapsed)
        if (not is_subscription_cli and self._durable_budget_store is not None
                and not self._durable_budget_store.reserve_token_count(execution_id, budget)):
            return GatewayResult("denied", reason_code="durable_token_count_budget_exhausted",
                                 execution_id=execution_id, invocation_count=current_count)
        if is_subscription_cli:
            input_tokens = 0
        else:
            try:
                input_tokens = adapter.count_input_tokens(provider_payload, model=request["model"],
                                                          timeout_seconds=remaining_time,
                                                          output_schema=output_schema)
            except Exception:
                with self._lock:
                    self._blocked.add(execution_id)
                return GatewayResult("failed", reason_code="input_token_count_unavailable", execution_id=execution_id,
                                     invocation_count=current_count)
            if isinstance(input_tokens, bool) or not isinstance(input_tokens, int) or input_tokens < 0:
                with self._lock:
                    self._blocked.add(execution_id)
                return GatewayResult("failed", reason_code="input_token_count_invalid", execution_id=execution_id,
                                     invocation_count=current_count)
        if structured:
            try:
                still_approved = self._approval_check(request["approval_id"], scope)
                still_authorized = all(self._permission_check(p, scope) for p in required_permissions)
                cancelled = self._cancellation_check(request["cancellation_token"])
            except Exception:
                still_approved = still_authorized = False
                cancelled = True
            if not still_approved or not still_authorized or cancelled:
                return GatewayResult("denied", reason_code="structured_authority_changed",
                                     execution_id=execution_id, invocation_count=current_count)
        with self._lock:
            spent_input, spent_output = self._spent[execution_id]
            if not is_subscription_cli and spent_input + input_tokens > budget["max_input_tokens"]:
                return GatewayResult("denied", reason_code="aggregate_input_budget_exhausted",
                                     execution_id=execution_id, invocation_count=current_count)
            output_cap = min(model_capability["max_output_tokens"], budget["max_output_tokens"] - spent_output)
            if output_cap <= 0:
                return GatewayResult("denied", reason_code="aggregate_output_budget_exhausted",
                                     execution_id=execution_id, invocation_count=current_count)
            self._counts[execution_id] = current_count + 1
            invocation_count = current_count + 1
            if not is_subscription_cli:
                self._spent[execution_id][0] += input_tokens
                self._network_requests[execution_id] += 1
        if self._durable_budget_store is not None:
            reserved_output = self._durable_budget_store.reserve_generation(
                execution_id, input_tokens, budget, model_capability["max_output_tokens"])
            if reserved_output is None:
                return GatewayResult("denied", reason_code="durable_aggregate_budget_exhausted",
                                     execution_id=execution_id, invocation_count=current_count)
            output_cap = min(output_cap, reserved_output)

        event = {
            **metrics,
            "operation": operation,
            **({"agent_id": request["agent_id"]} if structured else {}),
            "attempt_id": f"{execution_id}:{invocation_count}",
            "execution_id": execution_id,
            "provider": provider,
            "model": request["model"],
            "transport": request.get("transport", "api"),
            "fallback_reason": request.get("fallback_reason"),
            "task_id": request["task_id"],
            "workflow_id": request["workflow_id"],
            "workspace_id": request["workspace_id"],
            "reason_fingerprint": hashlib.sha256(request["reason"].encode("utf-8")).hexdigest(),
            "billing_type": billing_type,
            "attempt": invocation_count,
            "status": "started",
            "cost_amount": None,
            "cost_currency": None,
            "input_tokens": None,
            "cached_tokens": None,
            "output_tokens": None,
            "reasoning_tokens": None,
            "duration_ms": None,
            "network_requests": 1 if is_subscription_cli else 2,
        }
        try:
            if not self._usage_recorder(event):
                return GatewayResult("failed", reason_code="usage_record_failed", execution_id=execution_id,
                                     invocation_count=invocation_count)
        except Exception:
            with self._lock:
                self._blocked.add(execution_id)
            return GatewayResult("failed", reason_code="usage_record_failed", execution_id=execution_id,
                                 invocation_count=invocation_count)

        attempt_started = time.monotonic()
        remaining_time = budget["timeout_seconds"] - (attempt_started - self._started[execution_id])
        if remaining_time <= 0:
            self._finish_usage(event, "failed", None, duration_ms=0)
            with self._lock:
                self._blocked.add(execution_id)
            return GatewayResult("failed", reason_code="task_duration_exhausted", execution_id=execution_id,
                                 invocation_count=invocation_count)
        try:
            response = adapter.invoke(provider_payload, model=request["model"], timeout_seconds=remaining_time,
                max_output_tokens=output_cap, idempotency_key=f"{execution_id}:{invocation_count}",
                cancellation_token=request["cancellation_token"],
            )
        except Exception as error:
            self._finish_usage(event, "failed", None, duration_ms=int((time.monotonic() - attempt_started) * 1000))
            with self._lock:
                # A transport timeout can mean that the provider completed the
                # generation. Do not retry until its exposure is reconciled.
                self._blocked.add(execution_id)
            reason_code = "provider_outcome_unknown"
            if request.get("transport") == "cli":
                from providers.codex_cli import safe_cli_failure_code
                reason_code = safe_cli_failure_code(error) or reason_code
            return GatewayResult("failed", reason_code=reason_code, execution_id=execution_id,
                                 invocation_count=invocation_count)
        if not isinstance(response, Mapping) or not isinstance(response.get("output"), Mapping):
            self._finish_usage(event, "failed", response.get("usage") if isinstance(response, Mapping) else None,
                               duration_ms=int((time.monotonic() - attempt_started) * 1000))
            with self._lock:
                self._blocked.add(execution_id)
            return GatewayResult("failed", reason_code="invalid_provider_response", execution_id=execution_id,
                                 invocation_count=invocation_count)
        output = response["output"]
        try:
            output_valid = Draft202012Validator(output_schema, registry=Registry()).is_valid(output)
        except Exception:
            output_valid = False
        if not output_valid:
            self._finish_usage(event, "failed", response.get("usage"),
                               duration_ms=int((time.monotonic() - attempt_started) * 1000))
            with self._lock:
                # The response is known, but its usage is not yet reconciled
                # into task totals on this rejected path.
                self._blocked.add(execution_id)
            return GatewayResult("failed", reason_code="output_contract_failed", execution_id=execution_id,
                                 invocation_count=invocation_count)
        usage = self._normalize_usage(response.get("usage"), event.get("billing_type", "unknown"))
        duration_ms = int((time.monotonic() - attempt_started) * 1000)
        usage["duration_ms"] = duration_ms
        if (not is_subscription_cli or structured) and (usage["input_tokens"] is None or usage["output_tokens"] is None):
            self._finish_usage(event, "failed", usage, duration_ms=duration_ms)
            with self._lock:
                self._blocked.add(execution_id)
            return GatewayResult("failed", reason_code="usage_reconciliation_required", usage=usage,
                                 execution_id=execution_id, invocation_count=invocation_count)
        if (not is_subscription_cli and usage["input_tokens"] is not None
                and (usage["input_tokens"] > budget["max_input_tokens"] or usage["input_tokens"] > input_tokens)):
            self._finish_usage(event, "failed", usage, duration_ms=duration_ms)
            with self._lock:
                self._blocked.add(execution_id)
            return GatewayResult("failed", reason_code="input_budget_exceeded", usage=usage,
                                 execution_id=execution_id, invocation_count=invocation_count)
        if (not is_subscription_cli or structured) and usage["output_tokens"] is not None and usage["output_tokens"] > output_cap:
            self._finish_usage(event, "failed", usage, duration_ms=duration_ms)
            with self._lock:
                self._blocked.add(execution_id)
            return GatewayResult("failed", reason_code="output_budget_exceeded", usage=usage,
                                 execution_id=execution_id, invocation_count=invocation_count,
                                 provider_completed=structured and is_subscription_cli)
        if structured and is_subscription_cli and usage["input_tokens"] > budget["max_input_tokens"]:
            self._finish_usage(event, "failed", usage, duration_ms=duration_ms)
            with self._lock:
                self._blocked.add(execution_id)
            return GatewayResult("failed", reason_code="input_budget_exceeded", usage=usage,
                                 execution_id=execution_id, invocation_count=invocation_count, provider_completed=True)
        with self._lock:
            if is_subscription_cli:
                over_budget = False
            else:
                prior_input, prior_output = self._spent[execution_id]
                self._spent[execution_id] = [prior_input - input_tokens + usage["input_tokens"],
                                             prior_output + usage["output_tokens"]]
                if self._spent[execution_id][0] > budget["max_input_tokens"] or self._spent[execution_id][1] > budget["max_output_tokens"]:
                    self._blocked.add(execution_id)
                    over_budget = True
                else:
                    over_budget = False
        if over_budget:
            self._finish_usage(event, "failed", usage, duration_ms=duration_ms)
            return GatewayResult("failed", reason_code="aggregate_budget_exceeded", usage=usage,
                                 execution_id=execution_id, invocation_count=invocation_count)
        if not self._finish_usage(event, "succeeded", usage, duration_ms=duration_ms):
            with self._lock:
                self._blocked.add(execution_id)
            return GatewayResult("failed", reason_code="usage_finalize_failed", usage=usage,
                                 execution_id=execution_id, invocation_count=invocation_count)
        if response.get('retention_failed') is True:
            return GatewayResult('failed',reason_code='proposal_retention_failed',usage=usage,
                execution_id=execution_id,invocation_count=invocation_count,provider_completed=True)
        return GatewayResult("succeeded", output=dict(output), usage=usage, execution_id=execution_id,
                             invocation_count=invocation_count)

    def _finish_usage(self, started: Mapping[str, Any], status: str, usage: object,
                      *, duration_ms: int | None = None) -> bool:
        normalized = self._normalize_usage(usage, started.get("billing_type", "unknown"))
        event = dict(started)
        event.update(status=status, billing_type=normalized["billing_type"],
                     input_tokens=normalized["input_tokens"], output_tokens=normalized["output_tokens"],
                     cached_tokens=normalized["cached_tokens"], reasoning_tokens=normalized["reasoning_tokens"],
                     duration_ms=duration_ms,
                     cost_amount=normalized["cost_amount"], cost_currency=normalized["cost_currency"])
        try:
            return self._usage_recorder(event) is True
        except Exception:
            # The started event has already been recorded before the provider
            # invocation; accounting reconciliation can recover this attempt.
            return False

    @staticmethod
    def _normalize_usage(value: object, default_billing_type: object = "unknown") -> dict[str, Any]:
        if not isinstance(value, Mapping):
            value = {}
        billing_type = default_billing_type
        if billing_type not in {"metered", "subscription", "unknown"}:
            billing_type = "unknown"
        result: dict[str, Any] = {"billing_type": billing_type}
        for key in ("input_tokens", "output_tokens"):
            count = value.get(key)
            result[key] = count if isinstance(count, int) and not isinstance(count, bool) and count >= 0 else None
        for key in ("cached_tokens", "reasoning_tokens"):
            count = value.get(key)
            result[key] = count if isinstance(count, int) and not isinstance(count, bool) and count >= 0 else None
        result["cost_amount"] = value.get("cost_amount")
        result["cost_currency"] = value.get("cost_currency")
        return result

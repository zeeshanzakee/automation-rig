"""Wave 3 mock-only registered operations, routing and accounting."""
from copy import deepcopy
from dataclasses import asdict, replace
from pathlib import Path
import json
import tempfile
import unittest

from engine.ai_gateway import AIGateway, payload_metrics
from engine.dispatch import dispatch_tool
from engine.model_routing import Budget, Factors, Model, Request, select_model, load_machine_models
from engine.permissions import PermissionDecision
from engine.registry import validate_registry
from engine.usage import UsageLedger
from providers.codex_cli import CodexCLIAdapter
from providers.openai_responses import OpenAIResponsesAdapter
from tools.ai.structured import prepared_structured_call
from tests.test_ai_gateway import MockAdapter, INPUT_SCHEMA, OUTPUT_SCHEMA

ROOT = Path(__file__).resolve().parents[1]
POLICY = json.loads((ROOT / "config/model-routing.json").read_text())


class TestCommonAI(unittest.TestCase):
    def fixture(self, op="interpret", transport="api", adapter=None, approved=True, permission=None,
                cancel=None, caps=None):
        req = {"operation":op, "agent_id":"mary", "execution_id":"test-exec", "provider":"mock", "model":"configured-model",
               "transport":transport, "workflow_id":"requirements", "workspace_id":"fixture", "task_id":"RIG-fixture",
               "reason":"private reason", "approval_id":"approval", "cancellation_token":"cancel",
               "edit_scope":[], "context_refs":[], "input":{"prompt":"private text é"},
               "budget":{"max_invocations":1,"max_retries":0,"max_input_tokens":100,"max_output_tokens":50,"timeout_seconds":10}}
        if transport=="cli":
            req["budget"]["max_local_context_bytes"]=4096
        model=Model("luna","mock","configured-model",transport,"metered" if transport=="api" else "subscription",
                    (op,),200,100,30,True,True,1 if transport=="api" else None,"AUD" if transport=="api" else None)
        route=select_model(Request(req["task_id"],"mary",op,Factors(1,1,0,0,0,1,1,0),(op,),100,50,10),
                           POLICY,(model,),Budget(1,100,50,10,cost_minor=1,allow_paid_api=transport=="api"))
        # Mary policy can require Sol for trivial interpretation; use a verified adequate route.
        if route["decision"]!="execute":
            model=replace(model,profile="astra")
            route=select_model(Request(req["task_id"],"mary",op,Factors(1,1,0,0,0,1,1,0),(op,),100,50,10),
                               POLICY,(model,),Budget(1,100,50,10,cost_minor=1,allow_paid_api=transport=="api"))
        self.assertEqual(route["decision"],"execute")
        adapter=adapter or MockAdapter()
        self.events=[]; self.approvals=[]; self.permissions=[]
        def approval(a, scope):
            self.approvals.append(deepcopy(scope))
            return a=="approval" and approved
        def allow(p, scope):
            self.permissions.append(p)
            return permission(p, scope) if permission is not None else True
        capability={"max_timeout_seconds":30,"max_input_tokens":200,"max_output_tokens":100,
                    "max_context_bytes":4096,"billing_type":model.billing,
                    "structured_operations":{op:{"transport":transport,"input_schema":INPUT_SCHEMA,"output_schema":OUTPUT_SCHEMA}}}
        gateway=AIGateway(capabilities={"mock":{"enabled":True,"models":{"configured-model":caps or capability}}},
                          adapters={"mock":adapter},permission_check=allow,approval_check=approval,
                          usage_recorder=lambda ev:self.events.append(deepcopy(ev)) or True,cancellation_check=cancel)
        return req,route,gateway,adapter

    @staticmethod
    def dispatch(payload, allow=lambda req:PermissionDecision(True,"allowed")):
        return dispatch_tool({"tool_id":"ai."+payload["operation"],"version":"1.0.0","payload":payload}, permission_check=allow)

    def test_registered_operations_through_existing_gateway(self):
        for op in ("interpret","generate_structured"):
            req,route,gw,adapter=self.fixture(op)
            checked=[]
            def allowed(r):
                checked.append(r);return PermissionDecision(True,"allowed")
            self.assertEqual(self.dispatch(req,allowed)["result"]["reason_code"],"structured_host_not_prepared")
            self.assertEqual(adapter.calls,[])
            with prepared_structured_call(gw,req,route):
                got=self.dispatch(req,allowed)
                self.assertEqual(got["status"],"success",got)
                self.assertEqual(got["result"]["status"],"succeeded",got)
                self.assertEqual(self.dispatch(req)["result"]["reason_code"],"invocation_budget_exhausted")
            self.assertEqual(len(adapter.calls),1)
            self.assertEqual(adapter.calls[0][0]["operation"],op)
            self.assertEqual(adapter.calls[0][0]["edit_scope"],[])
            self.assertNotIn("ai.execute_coding",self.permissions)
            self.assertNotIn("process.execute",self.permissions)
            self.assertEqual(set(self.permissions),{"ai.invoke","network.external","telemetry.publish","approval.read"})
            self.assertTrue(all(r["scope"]["request_sha256"] for r in checked))
            self.assertEqual(self.approvals[0]["agent_id"],"mary")
            self.assertEqual(self.approvals[0]["payload_sha256"],self.events[0]["payload_sha256"])
            self.assertEqual(self.dispatch(req)["result"]["reason_code"],"structured_host_not_prepared")

    def test_denial_and_exact_authority(self):
        req,route,gw,adapter=self.fixture()
        self.assertEqual(gw.invoke(req).reason_code,"trusted_structured_route_required")
        for change in ({"decision":"request_model_upgrade","approval_required":True}, {"agent_id":"adam"},
                       {"task_id":"other"}, {"selected":{**route["selected"],"model":"unknown"}}):
            self.assertEqual(gw.invoke_structured(req,routing_decision={**route,**change}).reason_code,"structured_route_not_executable")
        with prepared_structured_call(gw,req,route):
            self.assertEqual(self.dispatch({**req,"input":{"prompt":"changed"}})["result"]["reason_code"],"structured_request_changed")
            denied=self.dispatch(req,lambda _:PermissionDecision(False,"grant_missing"))
            self.assertEqual(denied["status"],"denied")
            times=[]
            def revoked(r):
                times.append(r)
                return PermissionDecision(len(times)<=4,"allowed" if len(times)<=4 else "grant_expired")
            self.assertEqual(self.dispatch(req,revoked)["result"]["reason_code"],"permission_denied")
        self.assertEqual(adapter.calls,[])
        req,route,gw,adapter=self.fixture(approved=False)
        self.assertEqual(gw.invoke_structured(req,routing_decision=route).reason_code,"approval_required")
        self.assertEqual(adapter.count_calls,[])
        req,route,gw,adapter=self.fixture(cancel=lambda _:True)
        self.assertEqual(gw.invoke_structured(req,routing_decision=route).reason_code,"cancelled")
        self.assertEqual(adapter.calls,[])
        req,route,gw,adapter=self.fixture(permission=lambda p,s:p!="network.external")
        self.assertEqual(gw.invoke_structured(req,routing_decision=route).reason_code,"permission_denied")
        self.assertEqual(adapter.calls,[])

    def test_schema_and_budget_fail_closed(self):
        req,route,gw,adapter=self.fixture()
        for change in ({"edit_scope":["x.py"]},{"fallback_reason":"paid fallback"},
                       {"budget":{**req["budget"],"max_invocations":2}},
                       {"budget":{**req["budget"],"max_retries":1}},{"agent_id":"unknown"}):
            self.assertEqual(gw.invoke_structured({**req,**change},routing_decision=route).reason_code,"invalid_request")
        self.assertEqual(gw.invoke_structured({**req,"input":{"unexpected":1}},routing_decision=route).reason_code,"input_contract_failed")
        self.assertEqual(adapter.count_calls,[])
        req,route,gw,adapter=self.fixture(adapter=MockAdapter({"output":{"bad":"value"},"usage":{"input_tokens":3,"output_tokens":2}}))
        self.assertEqual(gw.invoke_structured(req,routing_decision=route).reason_code,"output_contract_failed")
        self.assertEqual(gw.invoke_structured(req,routing_decision=route).reason_code,"budget_reconciliation_required")
        self.assertEqual(len(adapter.calls),1)
        req,route,gw,adapter=self.fixture(caps={"max_timeout_seconds":30,"max_input_tokens":200,"max_output_tokens":100,"billing_type":"metered"})
        self.assertEqual(gw.invoke_structured(req,routing_decision=route).reason_code,"structured_capability_unavailable")
        self.assertEqual(adapter.calls,[])

    def test_cli_structured_prompt_and_limits(self):
        req,route,gw,adapter=self.fixture(transport="cli")
        with prepared_structured_call(gw,req,route):
            self.assertEqual(self.dispatch(req)["result"]["status"],"succeeded")
        self.assertIn("process.execute",self.permissions)
        self.assertEqual(adapter.count_calls,[])
        payload=adapter.calls[0][0]
        prompt=json.loads(CodexCLIAdapter._prompt(payload))
        self.assertEqual(prompt["operation"],"interpret")
        self.assertNotIn("edit_scope",prompt)
        self.assertNotIn("patch",prompt["instruction"].lower())
        self.assertEqual(CodexCLIAdapter.local_prompt_bytes(payload),len(CodexCLIAdapter._prompt(payload).encode()))
        self.assertEqual(json.loads(OpenAIResponsesAdapter._request_input(payload))["operation"],"interpret")
        req,route,gw,adapter=self.fixture(transport="cli",adapter=MockAdapter({"output":{"answer":"ok"},"usage":{"input_tokens":101,"output_tokens":2}}))
        self.assertEqual(gw.invoke_structured(req,routing_decision=route).reason_code,"input_budget_exceeded")
        req,route,gw,adapter=self.fixture(transport="cli",adapter=MockAdapter({"output":{"answer":"ok"},"usage":{}}))
        self.assertEqual(gw.invoke_structured(req,routing_decision=route).reason_code,"usage_reconciliation_required")
        req,route,gw,adapter=self.fixture(transport="cli")
        adapter.local_prompt_bytes=CodexCLIAdapter.local_prompt_bytes
        req["budget"]["max_local_context_bytes"]=1
        self.assertEqual(gw.invoke_structured(req,routing_decision=route).reason_code,"cli_local_context_limit_exceeded")
        self.assertEqual(adapter.calls,[])

    def test_local_metrics_are_not_actual_tokens(self):
        req,route,gw,adapter=self.fixture()
        self.assertEqual(gw.invoke_structured(req,routing_decision=route).status,"succeeded")
        start,end=self.events
        metrics=payload_metrics(adapter.calls[0][0])
        self.assertEqual({k:start[k] for k in metrics},metrics)
        self.assertEqual({k:end[k] for k in metrics},metrics)
        self.assertIsNone(start["input_tokens"])
        self.assertEqual(end["input_tokens"],3)
        self.assertEqual(end["output_tokens"],2)
        self.assertEqual(end["agent_id"],"mary")
        with tempfile.TemporaryDirectory() as tmp:
            ledger=UsageLedger(Path(tmp)/"rig.db")
            self.assertTrue(ledger(start));self.assertTrue(ledger(end))
            saved=ledger._payload({**end,"input":req["input"],"reason":req["reason"]})
            self.assertNotIn("input",saved);self.assertNotIn("reason",saved)
            self.assertNotIn("private",json.dumps(saved))
            self.assertEqual(saved["local_payload_bytes"],metrics["local_payload_bytes"])
            self.assertEqual(saved["local_token_estimate"],metrics["local_token_estimate"])
            self.assertEqual(saved["input_tokens"],3)

    def test_routing_inventory_modes_and_actual_capability(self):
        cli=Model("luna","mock","machine-cli","cli","subscription",("interpret","generate_structured"),200,100,30,True,True)
        api=replace(cli,model="machine-api",transport="api",billing="metered",max_cost_minor=5,currency="AUD")
        config={"execution_mode":"api_only","providers":{"mock":{"enabled":True,"transports":{"api":{"enabled":True},"cli":{"enabled":True}},
             "models":{m.model:{"max_input_tokens":200,"max_output_tokens":100,"capabilities":["interpret"],"billing_type":m.billing} for m in (cli,api)}}}}
        inventory=load_machine_models([asdict(cli),asdict(api)],config)
        self.assertEqual(len(inventory),1);self.assertEqual(inventory[0].model,"machine-api")
        self.assertEqual(inventory[0].capabilities,("interpret",))
        req=Request("RIG-fixture","idris","interpret",Factors(1,1,0,0,0,1,1,0),("interpret",),100,50,10)
        budget=Budget(1,100,50,10)
        self.assertEqual(select_model(req,POLICY,inventory,budget)["decision"],"await_provider_availability")
        self.assertEqual(select_model(replace(req,deterministic_available=True),POLICY,inventory,budget)["decision"],"execute_deterministically")
        self.assertEqual(select_model(replace(req,required_capabilities=("generate_structured",)),POLICY,inventory,replace(budget,allow_paid_api=True,cost_minor=5))["decision"],"await_provider_availability")
        self.assertEqual(select_model(req,POLICY,inventory,replace(budget,allow_paid_api=True,cost_minor=5))["selected"]["model"],"machine-api")
        with self.assertRaises(ValueError):
            load_machine_models([asdict(cli)],{**config,"execution_mode":"invalid"})
        self.assertEqual(validate_registry(ROOT),[])

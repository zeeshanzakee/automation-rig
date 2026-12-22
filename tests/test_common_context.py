"""Wave 2 mandatory tests: isolated exact permission and data fixtures."""
import copy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from engine import vector
from engine.backlog import flatten_items
from engine.dispatch import dispatch_tool
from engine.knowledge.indexer import Source
from engine.knowledge.retriever import retrieve
from engine.permissions import PermissionDecision
from engine.planning import load_planning_baseline
from engine.registry import ROOT, validate_registry
from engine.requirements import assess_engineering_context
from engine.self_build import build_coding_context, CodingContextError
from engine.state import ExecutionStateStore
from engine.workflow import execute_registered_skill, resolve_agent_skill_subset


def allow(request):
    return PermissionDecision(True, "allowed")


def call(tool, payload, check=None):
    return dispatch_tool({"tool_id": tool, "version": "1.0.0", "payload": payload},
                         permission_check=check)


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


class TestCommonContext(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / "source"
        self.root.mkdir()
        git(self.root, "init", "-q")
        git(self.root, "config", "user.email", "fixture@example.invalid")
        git(self.root, "config", "user.name", "Fixture")
        self.code = "def helper():\n    return 1\ndef run():\n    return helper()\ndef unrelated():\n    return 9\n"
        (self.root / "module.py").write_text(self.code)
        (self.root / "knowledge").mkdir()
        self.records = [Source("K-1", "project-a", "lesson:1", "retry timeout"),
                        Source("K-10", "project-a", "lesson:10", "retry budget"),
                        Source("K-1", "project-b", "secret:other", "private project")]
        (self.root / "knowledge/catalogue.json").write_text(json.dumps({"items":[r.__dict__ for r in self.records]}))
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "fixture")
        self.commit = git(self.root, "rev-parse", "HEAD")
        self.ctx = {"workspace_root":str(self.root), "path":"module.py", "commit":self.commit,
                    "selection":{"mode":"symbols", "symbols":["run"]}}
        self.knowledge = {"workspace_root":str(self.root), "path":"knowledge/catalogue.json",
                          "scope":"project-a", "source_id":"K-1", "query":None,
                          "source_ref":None,"limit":10}
        self.access = vector.VectorAccessContext("project-a")

    def test_committed_context_projection_and_permissions(self):
        # The live checkout is not allowed to substitute for committed content.
        (self.root/"module.py").write_text("def run(): return 99\n")
        seen=[]
        def check(req):
            seen.append((req["permission"],req["scope"]))
            return allow(req)
        result = call("code.analyse_ast", self.ctx, check)
        self.assertEqual(result["status"], "success", result)
        payload=result["result"]
        self.assertEqual(payload["sha256"],hashlib.sha256(self.code.encode()).hexdigest())
        self.assertEqual(payload["projection"]["included_symbols"],["helper","run"])
        self.assertEqual(payload["projection"]["omitted_symbols"],["unrelated"])
        self.assertEqual({p for p,_ in seen},{"git.read","filesystem.read"})
        self.assertTrue(all(s["path"] in (str(self.root),str(self.root/"module.py")) for _,s in seen))
        with patch("tools.code.context._git_bytes") as read:
            self.assertEqual(call("code.analyse_ast",self.ctx)["status"],"denied")
            self.assertEqual(call("code.analyse_ast",{**self.ctx,"path":"../outside.py"},allow)["status"],"denied")
            count=0
            def revoked(req):
                nonlocal count
                count+=1
                return allow(req) if count<=2 else PermissionDecision(False,"grant_expired")
            self.assertEqual(call("code.analyse_ast",self.ctx,revoked)["result"]["status"],"rejected")
            read.assert_not_called()
        self.assertEqual(call("code.analyse_ast",{**self.ctx,"selection":{"mode":"symbols","symbols":["absent"]}},allow)["result"]["status"],"rejected")

    def test_mary_scoped_recommendations(self):
        story={"id":"RIG-fixture","requirement_refs":["REQ-1"],"non_functional_requirement_refs":["NFR-1"],
               "files_to_read":["module.py"],"symbols":["module.py::run"]}
        approved=[{"id":"REQ-1"},{"id":"NFR-1"}]
        result=assess_engineering_context(self.root,self.commit,story,approved,[],["module.py"])
        self.assertEqual(result["status"],"complete")
        self.assertEqual(result["linked_ids"]["requirements"],["NFR-1","REQ-1"])
        self.assertEqual(result,assess_engineering_context(self.root,self.commit,story,approved,[],["module.py"]))
        self.assertEqual(assess_engineering_context(self.root,self.commit,story,approved[:1],[],["module.py"])["status"],"needs_refinement")
        self.assertEqual(assess_engineering_context(self.root,self.commit,story,approved,[],[])["status"],"blocked")

    def test_exact_structured_keyword_retrieval(self):
        with patch("engine.vector.search") as semantic:
            exact=retrieve("project-a",self.records,access_context=self.access,source_id="K-1",query="retry",allow_semantic=True)
            self.assertEqual(exact["mode"],"exact")
            self.assertEqual([r["source_id"] for r in exact["matches"]],["K-1"])
            keyword=retrieve("project-a",self.records,access_context=self.access,source_id="missing",query="retry",allow_semantic=True)
            self.assertEqual(keyword["mode"],"keyword")
            self.assertEqual([r["source_id"] for r in keyword["matches"]],["K-1","K-10"])
            structured=retrieve("project-a",self.records,access_context=self.access,source_ref="lesson:10")
            self.assertEqual(structured["mode"],"structured")
            self.assertEqual(len(structured["matches"]),1)
            self.assertEqual(retrieve("project-a",self.records,access_context=self.access,source_id="missing")["matches"],[])
            with self.assertRaises(PermissionError):
                retrieve("project-b",self.records,access_context=self.access,source_id="K-1")
            with self.assertRaises(ValueError):
                retrieve("project-a",self.records+[self.records[0]],access_context=self.access,source_id="K-1")
            semantic.assert_not_called()

    def test_semantic_hint_reconciled_to_current_source(self):
        raw=self.records[0]
        row={"source_id":raw.source_id,"scope":raw.scope,"source_ref":raw.source_ref,
             "source_hash":hashlib.sha256(raw.text.encode()).hexdigest()}
        response={"ids":[["K-1","K-10","unknown"]],"metadatas":[[row,{**row,"source_hash":"stale"},row]],
                  "documents":[["untrusted vector text","stale","invented"]]}
        with patch("engine.vector.search",return_value=response) as semantic:
            empty=retrieve("project-a",self.records,access_context=self.access,query="unmatched")
            self.assertEqual(empty["matches"],[])
            semantic.assert_not_called()
            with self.assertRaises(PermissionError):
                retrieve("project-a",self.records,access_context=self.access,query="unmatched",allow_semantic=True)
            semantic.assert_not_called()
            result=retrieve("project-a",self.records,access_context=self.access,query="unmatched",allow_semantic=True,
                            semantic_permission_check=lambda permission, scope: PermissionDecision(
                                permission=="vector.read" and scope=={"resource":"vector_collection","scope":"project-a"}, "allowed"),
                            semantic_backend=semantic)
            self.assertEqual(result["mode"],"semantic")
            self.assertEqual([r["text"] for r in result["matches"]],[raw.text])
            semantic.assert_called_once_with("project-a","unmatched",access_context=self.access)
        with patch("engine.vector.search",return_value={"ids":[["K-1"]],"metadatas":[[{**row,"scope":"project-b"}]]}) as semantic:
            self.assertEqual(retrieve("project-a",self.records,access_context=self.access,query="unmatched",allow_semantic=True,semantic_permission_check=lambda *_: PermissionDecision(True,"allowed"),semantic_backend=semantic)["matches"],[])

    def test_registered_knowledge_scope_and_skill_dispatch(self):
        self.assertEqual(call("knowledge.search",self.knowledge)["status"],"denied")
        self.assertEqual(call("knowledge.search",{**self.knowledge,"path":"module.py"},allow)["status"],"denied")
        checks=0
        def revoked(req):
            nonlocal checks
            checks+=1
            return allow(req) if checks<=2 else PermissionDecision(False,"grant_expired")
        self.assertEqual(call("knowledge.search",self.knowledge,revoked)["result"]["status"],"rejected")
        with patch("engine.vector.search") as semantic:
            result=call("knowledge.search",self.knowledge,allow)
            self.assertEqual(result["result"]["mode"],"exact",result)
            self.assertEqual(len(result["result"]["matches"]),1)
            result=call("knowledge.get",{k:self.knowledge[k] for k in ("workspace_root","path","scope","source_id")},allow)
            self.assertEqual(result["result"]["mode"],"exact")
            agent=json.loads((ROOT/"agents/delivery.json").read_text())
            for name,value in (("common.retrieve_knowledge",self.knowledge),("common.retrieve_context",self.ctx)):
                result=execute_registered_skill(agent,name,value,workflow_id="wave2-fixture",
                    permission_check=allow,state_store=ExecutionStateStore(self.root.parent/"fixture.sqlite"),
                    idempotency_key=name,max_attempts=1,time_limit_seconds=15)
                self.assertEqual(result["status"],"success",result)
                self.assertEqual(result["trace"]["ai_invocations"],0)
            semantic.assert_not_called()
        self.assertEqual(validate_registry(ROOT),[])
        for p in (ROOT/"agents").glob("*.json"):
            agent=json.loads(p.read_text())
            self.assertTrue({"common.retrieve_context","common.retrieve_knowledge"}<=set(agent["skills"]))
            if agent["id"] not in ("intake","delivery","requirements","architecture"):
                self.assertFalse({"common.retrieve_context","common.retrieve_knowledge"}&set(agent.get("active_skills",[])))

    def test_existing_compiler_capsule_and_mandatory_links(self):
        baseline=load_planning_baseline(ROOT)
        task=copy.deepcopy(next(t for t in flatten_items(baseline.backlog) if t["id"]=="RIG-0002.6"))
        # Avoid unrelated live defects in a synthetic story-only baseline.
        baseline=replace(baseline,backlog={"items":[task]})
        target="tests/test_knowledge.py"
        task["coding_context_selection"]={target:{"mode":"append_only","symbols":[]}}
        coding={"budget":{"max_local_context_bytes":65536},"reason":"Fixture only"}
        commit=git(ROOT,"rev-parse","HEAD")
        args=(task,baseline,task["files_to_modify"],[target],ROOT,commit,coding)
        prompt, status=build_coding_context(*args)
        self.assertEqual(status["capsule_sha256"],hashlib.sha256(prompt.encode()).hexdigest())
        self.assertEqual((prompt,status),build_coding_context(*args))
        self.assertIn("test_specifications",status["component_bytes"])
        self.assertEqual(len(json.loads(prompt)["test_specifications"][0]["cases"]),4)
        absent=replace(baseline,test_specifications={"items":[]})
        with self.assertRaisesRegex(CodingContextError,"test_spec_missing_or_ambiguous"):
            build_coding_context(task,absent,*args[2:])


if __name__=="__main__":
    unittest.main()

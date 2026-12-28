"""Portable registry, authority and real Git/CLI pilot boundaries.

The provider and macOS isolation are deliberately not simulated as live
acceptance. Tests execute safe fixtures only; native commissioning remains UAT.
"""
from contextlib import contextmanager
from copy import deepcopy
from datetime import timedelta
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from engine import project_native as n, project_pilot as pilot
from engine.project_pilot_authority import stage, coding, coding_authorised, FLOW, WORKSPACE
from engine.dispatch import _TRUSTED_BINDINGS
from engine.commissioned_inputs import exact_scope
from engine.permissions import PermissionDecision
from engine.process import ProcessPolicy,run_process,ProcessResult
from engine.state import ExecutionStateStore
from engine.workflow import resolve_agent_skill_subset,execute_registered_skill
from tools.project import native

ROOT=n.ROOT
CORE="""import csv, io
from decimal import Decimal, InvalidOperation
def aggregate(csv_text):
    with io.StringIO(csv_text) as stream:
        reader=csv.DictReader(stream,strict=True)
        if not reader.fieldnames or not {'category','amount'} <= set(reader.fieldnames):
            raise ValueError('missing column amount/category')
        totals={}
        try:
            for row in reader:
                line=reader.line_num
                if None in row or None in row.values(): raise ValueError(f'row {line} malformed')
                category=row['category'].strip()
                if not category: raise ValueError(f'row {line} category missing')
                try:
                    amount=Decimal(row['amount'])
                    if not amount.is_finite() or amount.as_tuple().exponent < -2: raise InvalidOperation
                except InvalidOperation: raise ValueError(f'row {line} invalid amount')
                totals[category]=totals.get(category,Decimal(0))+amount
        except csv.Error as e: raise ValueError(f'row {reader.line_num+1} malformed') from e
        return [{'category':k,'amount':format(v,'.2f'),'currency':'AUD'} for k,v in sorted(totals.items())]
"""
CLI="""import json, sys
from pathlib import Path
from csv_core import aggregate
if __name__=='__main__':
    try: print(json.dumps(aggregate(Path(sys.argv[1]).read_text())))
    except ValueError as e:
        print(str(e),file=sys.stderr)
        raise SystemExit(2)
"""

class TestProjectNative(unittest.TestCase):
    def test_registry_and_host_only_coding(self):
        for role in ("development","testing","release","delivery","quality"):
            agent=json.loads((ROOT/"agents"/(role+".json")).read_text())
            val=resolve_agent_skill_subset(agent,ROOT)
            self.assertEqual(val.status,"resolved",val.error)
        data={"workspace_id":WORKSPACE,"workflow_id":FLOW,"task_id":"PRJ-001","edit_scope":list(pilot.SCOPE),"transport_mode":"cli_only","deterministic_edit":None}
        self.assertFalse(coding_authorised(data))
        tag=coding.set((data,lambda:True))
        try:
            self.assertTrue(coding_authorised(data));self.assertFalse(coding_authorised({**data,"task_id":"PRJ-002"}))
        finally:coding.reset(tag)
        self.assertEqual(native.prepare({},{} )["status"],"blocked")

    def test_registered_coding_schemas_and_route(self):
        from jsonschema import Draft202012Validator
        from engine.model_routing import Model
        data={"execution_id":"csv-test:implement","workspace_id":WORKSPACE,"task_id":"PRJ-001","workflow_id":FLOW,
            "workspace_root":"/workspace","repository_path":"/workspace/rig/projects/showcase-csv",
            "worktree_path":"/workspace/worktrees/candidate","branch":"rig/showcase-csv/candidate","provider":"openai",
            "model":"subscription-default","task_prompt":"bounded","reason":"test","approval_id":"approval",
            "cancellation_token":"cancel","edit_scope":list(pilot.SCOPE),"budget":n.CODING,
            "transport_mode":"cli_only","deterministic_edit":None}
        for name in ("development-implement","ai-execute_coding_task"):
            validator=Draft202012Validator(json.loads((ROOT/"contracts"/(name+"-input.v1.schema.json")).read_text()))
            self.assertTrue(validator.is_valid(data),list(validator.iter_errors(data)))
            self.assertFalse(validator.is_valid({**data,"task_id":"PRJ-002"}))
            self.assertFalse(validator.is_valid({**data,"edit_scope":["README.md"]}))
        model=Model("luna","openai","subscription-default","cli","subscription",("coding","interpret"),
                    16384,8192,300,True,True)
        with patch.object(n.host,"_inventory",return_value=model):
            self.assertEqual(n._route(ROOT,"solomon","session")["task_id"],"PRJ-001")
            self.assertEqual(n._route(ROOT,"idris","session")["selected"]["transport"],"cli")

    def test_scope_and_explicit_deny(self):
        expiry=(n.now()+timedelta(hours=48)).isoformat()
        wanted={"resource":"commissioning_input","workspace_id":WORKSPACE,"operation":"git.project_prepare","request_sha256":"a"*64}
        registration={"id":"git.project_prepare","status":"active","permissions":["git.read"]}
        with patch.object(n.LazyGrantStore,"grant_sets_for",return_value={k:[] for k in ("agent","workflow","workspace")}):
            check=n.checker(ROOT,{"expires_at":expiry},"development",{"git.read":[wanted]},lambda:True)
            row={"permission":"git.read","scope":wanted,"tool_registration":registration}
            self.assertTrue(check(row).allowed)
            self.assertFalse(check({**row,"scope":{**wanted,"request_sha256":"b"*64}}).allowed)
            deny={"principal":"development","workflow":FLOW,"workspace":WORKSPACE,"permission":"git.read","scope":wanted,
                  "effect":"deny","validity":{"expires_at":expiry}}
            with patch.object(n.LazyGrantStore,"grant_sets_for",return_value={k:[deny] for k in ("agent","workflow","workspace")}):
                self.assertEqual(check(row).reason_code,"explicit_deny")

    def test_failed_process_preserves_stderr(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp).resolve();exe=os.sys.executable
            exe=str(Path(exe).resolve())
            args=["-c","import sys;print('row 3 invalid amount',file=sys.stderr);sys.exit(2)"]
            policy=ProcessPolicy(path,(path,),{exe:[args]},frozenset(),lambda _:PermissionDecision(True,"allowed"),separate_stderr=True)
            result=run_process({"argv":[exe,*args],"cwd":str(path),"env":{},"timeout_seconds":5,"max_output_bytes":1024},policy=policy)
            self.assertEqual(result.exit_code,2);self.assertEqual(result.output,"");self.assertIn("row 3 invalid amount",result.stderr)

    def test_actual_provisioned_scaffold_and_unreviewed_files(self):
        from engine.foundation import populate
        with tempfile.TemporaryDirectory() as tmp:
            project=Path(tmp).resolve()
            populate(project,{"id":"showcase-csv","name":"Showcase CSV Reporter","type":"project","port":9002})
            subprocess.run(["git","init","-q","-b","main",str(project)],check=True)
            (project/"architecture/decisions/ADR-CSV-001.json").write_text("{}\n")
            rows=n.baseline(project)["inventory"]
            for rel in ("requirements/change_log.jsonl","monitoring/start.py","monitoring/frontend/index.html"):
                self.assertIn(rel,rows)
            unexpected=project/"src/unreviewed.py"
            unexpected.write_text("pass\n")
            with self.assertRaisesRegex(ValueError,"project_scaffold_has_unreviewed_files:.*src/unreviewed.py"):
                n.inventory(project)
            unexpected.unlink()
            (project/"monitoring/start.py").write_text("pass\n")
            with self.assertRaisesRegex(ValueError,"project_monitoring_template_changed:monitoring/start.py"):
                n.inventory(project)

    def test_real_registered_git_lifecycle_and_fixture_oracle(self):
        with tempfile.TemporaryDirectory() as tmp:
            work=Path(tmp).resolve();project=work/"project";project.mkdir()
            subprocess.run(["git","init","-q","-b","main",str(project)],check=True)
            from engine.foundation import populate
            populate(project,{"id":"showcase-csv","name":"Showcase CSV Reporter","type":"project","port":9002})
            (project/"architecture/decisions/ADR-CSV-001.json").write_text("{}\n")
            initial=n.baseline(project)
            sid="csv-"+"a"*16
            plan={"session_id":sid,"project":str(project),"workspace":str(work),
                "candidate":str(work/"candidate"),"integration":str(work/"integrated"),
                "branch":"rig/showcase-csv/candidate","integration_branch":"rig/showcase-csv/integration","initial":initial}
            state=ExecutionStateStore(work/"rig.db")
            def registered(phase,data):
                role,name,tool=n.TOOLS[phase];payload={"workspace_id":WORKSPACE,"input":{"session_id":sid,"phase":phase,"data":data}}
                scopes=exact_scope(payload,tool,_TRUSTED_BINDINGS[tool]["permissions"])
                def check(row):return PermissionDecision(row["scope"]==scopes.get(row["permission"]),"allowed" if row["scope"]==scopes.get(row["permission"]) else "permission_denied")
                token=stage.set((payload,plan,lambda:True))
                try:
                    agent=json.loads((ROOT/"agents"/(role+".json")).read_text())
                    result=execute_registered_skill(agent,role+"."+name,payload,workflow_id=FLOW,permission_check=check,
                        state_store=state,idempotency_key=sid+":"+phase,max_attempts=1,time_limit_seconds=60,repo_root=ROOT)
                    self.assertEqual(result["status"],"success",result)
                    rec=n.call(ROOT,plan,state,phase,role,role+"."+name,payload,None)
                    self.assertEqual(rec["execution_id"],result["execution_id"])
                    self.assertEqual(rec["output"],result["output"])
                    return rec
                finally:stage.reset(token)
            prepared=registered("prepare",{})["output"]["data"];base=prepared["baseline"];candidate=Path(plan["candidate"])
            (candidate/"src").mkdir();(candidate/pilot.SCOPE[0]).write_text(CORE);(candidate/pilot.SCOPE[1]).write_text(CLI)
            source=n.scope_source(plan,candidate,base)
            # Rework forks a second registered worktree from the unchanged project.
            retained=plan
            sid="csv-"+"b"*16
            plan={**plan,"session_id":sid,"initial":{**initial,"head":base},
                  "candidate":str(work/"corrective"),"branch":"rig/showcase-csv/corrective",
                  "seed":{"path":str(candidate),"source":source},"corrective":True}
            registered("prepare",{"seed":plan["seed"]})
            self.assertEqual(n.scope_source(plan,Path(plan["candidate"]),base),source)
            self.assertEqual(n.scope_source(retained,candidate,base),source)
            candidate=Path(plan["candidate"])
            # Safe test fixture, no claim of actual Seatbelt enforcement.
            # The portable oracle is exercised against real subprocesses.
            rows=[]
            for c in pilot.CASES:
                f=work/"input.csv";f.write_text(c.csv);before=f.read_bytes()
                r=subprocess.run([os.sys.executable,"-B",str(candidate/pilot.SCOPE[1]),str(f)],capture_output=True,text=True)
                rows.append({"case_id":c.id,"exit_code":r.returncode,"stdout":r.stdout,"stderr":r.stderr,"input_before":before,"input_after":f.read_bytes()})
            result=pilot.assess_suite(rows);self.assertTrue(result["behavioral_checks_passed"],result)
            # Test only the Git gate sequencing with explicit synthetic evidence.
            test={"output":{"data":{"source":source,"passed":True}}}
            review={"source":source["fingerprint"],"test_sha256":n.digest(test),
                    "judgments":{k:{"status":"passed"} for k in ("architecture","contracts","coverage","permission","security","traceability")}}
            with self.assertRaises(ValueError):native.review_gate(source,test,{**review,"source":"wrong"})
            committed=registered("commit",{"source":source,"test":test,"review":review})["output"]["data"]
            gate=registered("merge_gate",{"source":source,"test":test,"review":review,"commit":committed})
            merge=registered("integrate",{"source":source,"commit":committed,"gate":gate})["output"]["data"]
            self.assertEqual(n.scope_source(plan,Path(plan["integration"]),base),source)
            self.assertEqual(n.git_text(project,"rev-parse","HEAD"),base)
            self.assertNotEqual(merge["commit"],base)
            self.assertFalse((project/pilot.SCOPE[0]).exists())
            release=registered("release_candidate",{"source":source,"test":test,"review":review,"merge":merge})
            self.assertFalse(release["output"]["data"]["production_promotion"])

if __name__=="__main__":unittest.main()

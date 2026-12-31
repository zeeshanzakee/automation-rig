"""Network-free commissioning checks; runnable via unittest or pytest."""
import copy
from contextlib import closing
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from engine.ai_gateway import AIGateway, GatewayResult
from engine.backlog import flatten_items
from engine.budgets import DurableBudgetStore, BudgetStoreError, session_budget_context
from engine.coding_context import project_python
from engine.planning import load_planning_baseline
from engine.proposal_retention import retain_proposal
from engine.self_build import build_coding_context, CodingContextError
from providers.codex_cli import CodexCLIAdapter, _artifact_directory
from tools.ai.execute_coding_task import PROPOSAL_SCHEMA, proposal_prompt, _edit_state, _reconstruct_edit

LIMITS={'max_stories':2,'max_duration_seconds':10800,'max_provider_invocations':2,
        'max_input_tokens':32768,'max_output_tokens':8192,'max_cost_microusd':0}
BUDGET={'max_invocations':1,'max_input_tokens':16384,'max_output_tokens':4096,
        'max_retries':0,'timeout_seconds':300,'max_local_context_bytes':65536}
ROOT=Path(__file__).resolve().parents[1]


class EfficiencyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve();self.db=self.root/'rig.db'
        self.store=DurableBudgetStore(self.db,'fixture');self.store.begin_session('session',LIMITS,4102444800)
        self.work=self.root/'candidate';self.work.mkdir();self.file=self.work/'mod.py'
        self.source='import math\n\ndef f():\n    return 1\n\ndef g():\n    return 3\n'
        self.file.write_text(self.source)
        self.before=_edit_state(self.work,'mod.py')
        self.entry={'path':'mod.py','kind':'full','sha256':self.before[2],'content':self.source}
        self.task={'proposal_contract_version':2,'source_context':{'commit':'a'*40,'files':[self.entry]}}
        self.prompt=json.loads(proposal_prompt(json.dumps(self.task),[{'path':'mod.py','previous_sha256':self.before[2],'exists':True}]))
        self.change={'path':'mod.py','previous_sha256':self.before[2],'edits':[{'before':'return 1','after':'return 2'}]}
        self.output={'changes':[self.change],'summary':'change f'}

    def test_actual_overrun_and_legacy_preserved(self):
        s=self.store;s.reserve_session_effect('session','provider:exec',invocations=1,input_tokens=16384,output_tokens=4096)
        args=dict(input_tokens=14722,output_tokens=6416,cost_microusd=None,subscription_no_metered_charge=True)
        s.settle_session_effect('session','provider:exec',**args);s.settle_session_effect('session','provider:exec',**args)
        view=s.session_snapshot('session')
        self.assertEqual(view['accounting_state'],'known_overrun');self.assertEqual(view['unknown'],0)
        self.assertEqual(view['known_overruns'][0]['excess'],{'output_tokens':2320})
        self.assertEqual(view['actual_reported'],{'input_tokens':14722,'output_tokens':6416})
        self.assertEqual(view['reserved_exposure']['output_tokens'],4096)
        self.assertEqual(view['charged_exposure']['output_tokens'],6416)
        with closing(s._connect()) as c:c.execute("UPDATE continuation_budgets SET unknown=1 WHERE session_id='session'")
        self.assertEqual(s.session_snapshot('session')['unknown'],1)
        self.assertEqual(DurableBudgetStore.inspect_session(self.db,'session')['accounting_state'],'known_overrun')
        self.assertEqual(DurableBudgetStore.inspect_session(self.db,'session')['unknown'],1)
        with self.assertRaisesRegex(BudgetStoreError,'session_known_budget_overrun'):
            s.reserve_session_effect('session','provider:new',invocations=1)

    def test_unknown_distinct(self):
        self.store.reserve_session_effect('session','provider:exec',invocations=1,input_tokens=16384,output_tokens=4096)
        self.store.settle_session_effect('session','provider:exec',input_tokens=None,output_tokens=None,cost_microusd=None,ambiguous=True)
        self.assertEqual(self.store.session_snapshot('session')['accounting_state'],'unknown')
        with self.assertRaisesRegex(BudgetStoreError,'session_accounting_reconciliation_required'):
            self.store.reserve_session_effect('session','provider:new',invocations=1)

    def test_anchored_change_preserves_unrelated_bytes(self):
        content=_reconstruct_edit(self.work,'mod.py',self.before,self.change,self.entry)
        self.assertEqual(content.decode(),self.source.replace('return 1','return 2'))
        self.assertEqual(self.file.read_text(),self.source)

    def test_full_existing_replacement_and_bad_syntax_rejected(self):
        for proposed in ({'path':'mod.py','previous_sha256':self.before[2],'content':'print(1)'},
                         {**self.change,'edits':[{'before':'return 1','after':'return ('}]}):
            with self.assertRaises(ValueError):_reconstruct_edit(self.work,'mod.py',self.before,proposed,self.entry)
        self.assertEqual(self.file.read_text(),self.source)

    def test_ambiguous_overlapping_and_stale_anchors(self):
        for edits in ([{'before':'return','after':'yield'}],
                      [{'before':'return 1','after':'return 2'},{'before':'1','after':'4'}],
                      [{'before':'nonexistent','after':'2'}]):
            with self.assertRaises(ValueError):_reconstruct_edit(self.work,'mod.py',self.before,{**self.change,'edits':edits},self.entry)
        self.file.write_text(self.source+'# user edit\n')
        with self.assertRaisesRegex(ValueError,'source_changed'):_reconstruct_edit(self.work,'mod.py',self.before,self.change,self.entry)

    def test_explicit_symbols_and_omitted_anchor_rejected(self):
        projection=project_python(self.source,{'mode':'symbols','symbols':['f']})
        self.assertEqual(projection['omitted_symbols'],['g'])
        entry={**self.entry,'kind':'python_symbols','content':projection}
        self.assertIn(b'return 2',_reconstruct_edit(self.work,'mod.py',self.before,self.change,entry))
        with self.assertRaisesRegex(ValueError,'provider_anchor_invalid'):
            _reconstruct_edit(self.work,'mod.py',self.before,{**self.change,'edits':[{'before':'return 3','after':'return 4'}]},entry)
        with self.assertRaises(ValueError):project_python(self.source,{'mode':'symbols','symbols':['missing']})

    def test_read_only_signature_projection_omits_bodies(self):
        view=project_python(self.source,{'mode':'interfaces','symbols':['f']})
        self.assertEqual(view['interfaces'][0]['signature'],'def f():')
        self.assertTrue(view['implementation_bodies_omitted'])
        self.assertNotIn('return 1',json.dumps(view))

    def test_append_preserves_all_old_tests(self):
        entry={**self.entry,'kind':'python_append_only','content':project_python(self.source,{'mode':'append_only','symbols':[]})}
        result=_reconstruct_edit(self.work,'mod.py',self.before,{'path':'mod.py','previous_sha256':self.before[2],'append':'\ndef test_new():\n    assert True\n'},entry)
        self.assertTrue(result.startswith(self.source.encode()))
        with self.assertRaises(ValueError):_reconstruct_edit(self.work,'mod.py',self.before,self.change,entry)

    def test_native_tool_publishes_only_validated_anchors(self):
        from tools.ai import execute_coding_task as tool
        from engine.permissions import PermissionDecision
        payload={'execution_id':'exec','workspace_id':'rig-build','task_id':'RIG-0008.17','workflow_id':'improve_rig',
                 'worktree_path':str(self.work),'repository_path':str(self.root),'provider':'openai','model':'subscription-default',
                 'edit_scope':['mod.py'],'task_prompt':json.dumps(self.task),'reason':'Fixture only','approval_id':'fixture',
                 'cancellation_token':'fixture','budget':BUDGET}
        class Mock:
            def invoke(_self, request):
                return GatewayResult('succeeded',output=self.output,usage={'input_tokens':10,'output_tokens':5},invocation_count=1)
        permissions={k:{'resource':k} for k in ('ai.execute_coding','ai.invoke','network.external','filesystem.read',
            'filesystem.write','filesystem.create','telemetry.publish','approval.read')}
        with patch.object(tool,'_build_gateway',return_value=Mock()):
            result=tool.run(payload,{'_trusted_permission_scopes':permissions,
                                    '_trusted_permission_check':lambda *_:PermissionDecision(True,'allowed')})
        self.assertEqual(result['status'],'succeeded',result)
        self.assertEqual(self.file.read_text(),self.source.replace('return 1','return 2'))

    def test_gateway_retains_then_blocks_known_overrun(self):
        executable=self.root/'codex';executable.write_text('#!/bin/sh\nexit 99\n');executable.chmod(0o700)
        starts=[]
        def runner(argv,**kwargs):
            starts.append(argv);Path(argv[argv.index('--output-last-message')+1]).write_text(json.dumps(self.output))
            return subprocess.CompletedProcess(argv,0,stdout=json.dumps({'type':'turn.completed','usage':{'input_tokens':14722,'output_tokens':6416}}),stderr='')
        def retain(attempt,output,usage,request):
            self.assertTrue(_artifact_directory(self.work,attempt).exists())
            retain_proposal(self.db,session_id='session',execution_id='exec',attempt_id=attempt,candidate=self.work,
                task_id='RIG-0008.15',approval_id='fixture',budget=BUDGET,prompt=self.prompt,output=output,usage=usage,schema=PROPOSAL_SCHEMA)
        adapter=CodexCLIAdapter(executable=str(executable),worktree=self.work,runner=runner,proposal_retainer=retain)
        events=[]
        gateway=AIGateway(capabilities={'openai':{'enabled':True,'models':{'subscription-default':{'max_timeout_seconds':300,
            'max_input_tokens':30000,'max_output_tokens':12000,'billing_type':'subscription','max_context_bytes':65536,
            'input_schema':{'type':'object'},'output_schema':PROPOSAL_SCHEMA}}}},adapters={'openai':adapter},
            permission_check=lambda *_:True,approval_check=lambda *_:True,usage_recorder=lambda e:events.append(e) or True,
            durable_budget_store=self.store)
        request={'execution_id':'exec','provider':'openai','model':'subscription-default','transport':'cli','workflow_id':'improve_rig',
            'workspace_id':'rig-build','task_id':'RIG-0008.15','reason':'Fixture only','approval_id':'fixture','cancellation_token':'fixture',
            'edit_scope':['mod.py'],'input':{'prompt':json.dumps(self.prompt)},'context_refs':[{'ref':'backlog:RIG-0008.15','resource_scope':'task:RIG-0008.15'}], 'budget':BUDGET}
        token=session_budget_context.set((self.store,'session'))
        try:result=gateway.invoke(request);replay=gateway.invoke(request)
        finally:session_budget_context.reset(token)
        self.assertEqual(result.reason_code,'session_known_budget_overrun');self.assertEqual(result.status,'failed')
        self.assertIsNone(result.output);self.assertEqual(len(starts),1);self.assertEqual(replay.status,'denied')
        self.assertFalse(_artifact_directory(self.work,'exec:1').exists());self.assertEqual(self.file.read_text(),self.source)
        with closing(sqlite3.connect(self.db)) as c:
            raw,digest=c.execute('SELECT record_json,record_sha256 FROM retained_provider_proposals').fetchone()
        self.assertEqual(hashlib.sha256(raw.encode()).hexdigest(),digest)
        record=json.loads(raw);self.assertEqual(record['proposal'],self.output);self.assertEqual(record['status'],'retained_unapproved')
        self.assertIsNone(record['usage']['cost_amount']);self.assertEqual(events[-1]['output_tokens'],6416)
        self.assertEqual(events[-1]['status'],'succeeded')  # provider outcome, not permission to apply

    def test_real_context_compiler_projection_and_budget(self):
        plan=load_planning_baseline(ROOT);task=next(t for t in flatten_items(plan.backlog) if t['id']=='RIG-0002.6')
        commit=subprocess.check_output(['git','-C',str(ROOT),'rev-parse','HEAD'],text=True).strip()
        # Isolated measurement: do not dispatch the actual claim or ignore
        # commissioning defects in production; use only the story in a synthetic baseline.
        fixture=replace(plan,backlog={'items':[task]})
        task=copy.deepcopy(task);scope=task['files_to_modify'];target='tests/test_knowledge.py'
        task['coding_context_selection']={target:{'mode':'append_only','symbols':[]}}
        coding={'budget':{'max_local_context_bytes':65536},'reason':'Fixture only'}
        full=copy.deepcopy(task);del full['coding_context_selection']
        _,baseline=build_coding_context(full,fixture,scope,[target],ROOT,commit,coding)
        prompt,smaller=build_coding_context(task,fixture,scope,[target],ROOT,commit,coding)
        self.assertLess(smaller['cli_bytes'],baseline['cli_bytes']*.65)
        data=json.loads(prompt);self.assertEqual(len(data['test_specifications'][0]['cases']),4)
        projected=next(row['content'] for row in data['source_context']['files'] if row['path']==target)
        self.assertNotIn('definitions',projected)
        self.assertTrue(projected['omitted_symbols'])
        self.assertEqual(projected['included_symbols'],[])
        self.assertIn('rig-build/requirements/non-functional.json',[f['path'] for f in smaller['files']])
        with self.assertRaisesRegex(CodingContextError,'coding_context_budget_exceeded'):
            build_coding_context(task,fixture,scope,[target],ROOT,commit,{'budget':{'max_local_context_bytes':1024},'reason':'Fixture only'})

if __name__=='__main__':unittest.main()


def test_read_only_class_contract_omits_implementation_and_rejects_dynamic_members():
    source = """@dataclass
class Schedule(Base):
    zone: str = 'UTC'
    @classmethod
    async def available(cls, *, day: str) -> bool:
        'Check availability.'
        return internal_calendar_probe(day)
    class Item:
        def detail(self):
            return private_notes()
"""
    selection={"mode":"interfaces","symbols":["Schedule"]}
    view=project_python(source,selection)
    declaration=view["interfaces"][0]["class_definition"]
    assert "@dataclass" in declaration and "zone: str" in declaration and "@classmethod" in declaration
    assert "async def available(cls, *, day: str) -> bool:" in declaration
    assert "Check availability." in declaration and "def detail(self)" in declaration
    assert "internal_calendar_probe" not in declaration and "private_notes" not in declaration
    assert project_python(source,selection)==view
    import pytest
    with pytest.raises(ValueError,match="dynamic_class_interface"):
        project_python("class Schedule:\n    if flag: enabled = 1\n",selection)


def test_unresolved_decisions_and_sensitive_metadata_block_coding_context():
    import pytest
    plan=load_planning_baseline(ROOT)
    task=next(t for t in flatten_items(plan.backlog) if t["id"]=="RIG-0002.6")
    trusted=replace(plan,backlog={"items":[task]})
    commit=subprocess.check_output(["git","-C",str(ROOT),"rev-parse","HEAD"],text=True).strip()
    common=(trusted,task["files_to_modify"],["tests/test_knowledge.py"],ROOT,commit)
    coding={"budget":{"max_local_context_bytes":65536},"reason":"Fixture"}
    with pytest.raises(CodingContextError,match="decision_missing_or_ambiguous"):
        build_coding_context(dict(task,architecture_refs=["SD-999"]),*common,coding)
    with pytest.raises(CodingContextError,match="sensitive_metadata"):
        build_coding_context(dict(task,description="Bearer synthetic_credential_only"),*common,coding)

"""Focused disposable tests; no operational approvals or real provider calls."""
from copy import deepcopy
from datetime import datetime, timezone, timedelta
import hashlib
import json
from pathlib import Path

import pytest

from engine.approvals import ApprovalStore
from engine.backlog import dependency_is_satisfied, evidence_is_current, flatten_items
from engine.refinement import (prepare_refinement_recognition, record_refinement_recognition,
                               refinement_acceptance_matches)
from engine.regression import historical_acceptance_index


def write(root, path, value):
    p=root/path;p.parent.mkdir(parents=True,exist_ok=True)
    p.write_text(json.dumps(value,indent=2)+'\n');return p


def digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def fixture(tmp_path):
    root=tmp_path/'repo';root.mkdir();state=tmp_path/'trusted';state.mkdir()
    store=ApprovalStore(state/'approvals.db')
    (root/'src.py').write_text('bounded = True\n')
    source='a'*64;scope='b'*64
    origin='RIG-1000.1';target='RIG-1000.2';successor='RIG-1000.3'
    evidence='rig-build/builds/RIG-1000/evidence/implementation.json'
    review_ref='rig-build/builds/RIG-1000/evidence/review.json'
    junit='rig-build/builds/RIG-1000/evidence/historical.xml'
    write(root,evidence,{'task_id':origin,'status':'bounded_assessment'})
    review=write(root,review_ref,{'source_fingerprint':source,'reviewer':'reviewer','implementer':'implementer',
      'tasks':[{'task_id':origin,'verdict':'accepted','scope_digest':scope,'whole_task_accepted':False,'scope':'Only offline implementation'}]})
    (root/junit).write_text('<testsuite tests="1" failures="0" errors="0" skipped="0"><testcase classname="tests.test_demo" name="test_one"/></testsuite>')
    old={'approval_ref':'old-review','principal':'reviewer','action':'quality.assess','approval_kind':'workflow_continuation',
         'resource':{'resource':'independent_assessment','evidence_ref':review_ref},'fingerprint':digest(review),'source_fingerprint':source,'target_fingerprint':source,
         'approved_by':'human-operator','rationale':'Disposable historic bounded review fixture',
         'created_at':'2020-01-01T00:00:00Z','expires_at':'2021-01-01T00:00:00Z'}
    assert store.record(old).status=='stored'  # expired approval remains historical
    task={'id':target,'parent_id':'RIG-1000','title':'Refined offline capability','status':'ready','type':'implementation','dispatchable':True,'scope':['src.py'],'files_to_modify':['src.py'],
          'dependencies':[],'release':'0.1','milestone_ref':'MS-0.1','epic_ref':'EP-1','requirement_refs':['REQ-1'],'architecture_refs':['SD-072'],
          'acceptance_criteria':['One implemented offline capability'],'acceptance_criteria_refs':['AC-1'],'test_refs':['TST-1'],'required_tests':['TST-1'],
          'story_refinement':{'origin_task_id':origin,'successor_refs':[successor],'original_criteria':['Offline capability','Real execution'],
             'criterion_allocation':{'1':[target],'2':[successor]},'historical_acceptance':{'origin_task_id':origin,'prior_approval_ref':'old-review',
              'review_scope_digest':scope,'reviewed_source_fingerprint':source,'original_evidence_ref':evidence,
              'historical_junit':{'path':junit,'sha256':digest(root/junit),'passed':1},'unchanged_reviewed_files':{'src.py':digest(root/'src.py')}}}}
    children=[task,{'id':successor,'parent_id':'RIG-1000','title':'Real operation','status':'blocked','dependencies':[target]}]
    backlog=write(root,'rig-build/backlog.json',{'items':[{'id':'RIG-1000','title':'Package','status':'active','subtasks':children}]})
    write(root,'rig-build/requirements/functional.json',{'items':[{'id':'REQ-1','title':'One requirement','design_status':'approved','backlog_refs':[target],'acceptance_criteria_refs':['AC-1']}]})
    write(root,'rig-build/requirements/acceptance_criteria.json',{'items':[{'id':'AC-1','backlog_ref':target,'requirement_ref':'REQ-1','criteria':task['acceptance_criteria']}]})
    write(root,'rig-build/requirements/test_specifications.json',{'items':[{'id':'TST-1','backlog_ref':target,'requirement_ref':'REQ-1','acceptance_criteria_ref':'AC-1','cases':[{'id':'CASE-1','input_or_setup':'offline','expected':'passed','pytest_node_id':'tests.test_demo::test_one'}]}]})
    write(root,'rig-build/delivery/epics.json',{'items':[{'id':'EP-1','backlog_refs':[target],'requirement_refs':['REQ-1']}]})
    write(root,'rig-build/delivery/dependencies.json',{'items':[{'id':'DEP-3','backlog_ref':successor,'depends_on':[target]}]})
    write(root,'rig-build/delivery/milestones.json',{'items':[{'id':'MS-0.1','release_ref':'REL-0.1','backlog_refs':[target,successor],'exit_criteria':['AC-1'],'dependency_closure_refs':sorted([target,successor])}]})
    write(root,'rig-build/delivery/releases.json',{'items':[{'id':'REL-0.1','version':'0.1','milestone_refs':['MS-0.1']}]})
    write(root,'rig-build/architecture/approved-extensions.json',{'items':[]})
    (root/'governance/decisions').mkdir(parents=True);(root/'governance/decisions/README.md').write_text('SD-072\n')
    return root,store,backlog,task,successor,old,review,root/junit,root/evidence


def endorse(store, request, **changes):
    now=datetime.now(timezone.utc)
    record={**request['approval_request'],'approved_by':'human-operator','rationale':'Disposable explicit mapping acceptance',
            'created_at':(now-timedelta(seconds=1)).isoformat(),'expires_at':(now+timedelta(minutes=10)).isoformat()}
    record.update(changes)
    return store.record(record)


def task_from(backlog,target):return next(t for t in flatten_items(json.loads(backlog.read_bytes())) if t['id']==target)


def test_refinement_recognition_preserves_origin_and_no_current_assurance(fixture):
    root,store,backlog,task,successor,old,review,junit,original=fixture
    before=[digest(p) for p in (review,junit,original)]
    prepared=prepare_refinement_recognition(root,task['id'],store=store)
    assert prepared['status']=='ready_for_approval',prepared
    assert endorse(store,prepared).status=='stored'
    result=record_refinement_recognition(root,task['id'],prepared['expected_revision'],store=store)
    assert result['status']=='verified',result
    accepted=task_from(backlog,task['id']);pending=task_from(backlog,successor)
    assert accepted['status']=='verified' and dependency_is_satisfied(accepted)
    assert pending['status']=='blocked'
    assert before==[digest(p) for p in (review,junit,original)]
    history=json.loads((root/accepted['evidence_ref']).read_text())
    assert history['task_id']==task['id'] and history['prior']['prior_verdict']['task_id']==task['story_refinement']['origin_task_id']
    assert history['verification_status']=='historically passed'
    assert historical_acceptance_index(root,[accepted])[task['id']]['evidence_ref']==accepted['evidence_ref']
    assert refinement_acceptance_matches(root,accepted,history,store)
    assert not evidence_is_current(accepted,root,regression=None)
    changed=deepcopy(accepted);changed['priority']='P9';changed['title']='New display label'
    assert refinement_acceptance_matches(root,changed,history,store)
    changed['scope']=['different.py']
    assert not refinement_acceptance_matches(root,changed,history,store)
    (root/'src.py').write_text('bounded = False\n')
    assert not refinement_acceptance_matches(root,accepted,history,store)
    assert dependency_is_satisfied(accepted)  # no ordinary planning evidence reread


@pytest.mark.parametrize('fault', ['no_mapping','wrong_mapping','revision','gate','changed_source','bad_junit','bad_review','missing_prior','changed_criterion'])
def test_refinement_recognition_denies_without_mutation(fixture,fault):
    root,store,backlog,task,successor,old,review,junit,original=fixture
    prepared=prepare_refinement_recognition(root,task['id'],store=store)
    assert prepared['status']=='ready_for_approval',prepared
    if fault!='no_mapping':
        assert endorse(store,prepared,**({'fingerprint':'f'*64} if fault=='wrong_mapping' else {})).status=='stored'
    if fault in {'gate','missing_prior','changed_criterion'}:
        value=json.loads(backlog.read_bytes());t=next(t for t in flatten_items(value) if t['id']==task['id'])
        if fault=='gate':t['pending_verification_gates']=['actual-operation']
        if fault=='missing_prior':t['story_refinement']['historical_acceptance']['prior_approval_ref']='missing'
        if fault=='changed_criterion':t['acceptance_criteria'].append('uncovered criterion')
        write(root,'rig-build/backlog.json',value)
    if fault=='changed_source':(root/'src.py').write_text('modified\n')
    if fault=='bad_junit':junit.write_text('<testsuite tests="1" failures="1"><testcase classname="t" name="x"><failure/></testcase></testsuite>')
    if fault=='bad_review':review.write_text('{}')
    before=backlog.read_bytes()
    revision=hashlib.sha256(before).hexdigest() if fault!='revision' else 'f'*64
    result=record_refinement_recognition(root,task['id'],revision,store=store)
    assert result['status']=='blocked',result
    assert backlog.read_bytes()==before
    assert task_from(backlog,task['id'])['status']=='ready'
    assert task_from(backlog,successor)['status']=='blocked'

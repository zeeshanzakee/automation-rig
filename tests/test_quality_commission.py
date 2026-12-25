"""Review preparation/endorsement contract: no fabricated assessment evidence."""
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch, Mock
from engine import quality_commission as qc
from engine.registry import ROOT
from engine.workflow import resolve_agent_skill_subset
from engine.quality import evaluate_quality_gate
from tools.quality.evaluate_rules import assessment_fingerprint

class ReviewCommissionTests(unittest.TestCase):
    def test_registered_skill_resolves(self):
        result=resolve_agent_skill_subset(json.loads((ROOT/'agents/quality.json').read_text()),ROOT)
        self.assertEqual(result.status,'resolved',result.error)
        self.assertTrue(any(x['id']=='quality.prepare_review' for x in result.skills))

    def test_human_judgments_are_required_and_bound(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);candidate=root/'candidate';candidate.mkdir()
            ref='rig-build/builds/RIG-0007/evidence/noah.json'
            test=candidate/ref;test.parent.mkdir(parents=True);test.write_text('{"actor":"Noah"}')
            fp='a'*64;tid='RIG-0007.9';sid='fixture'
            report={'task_id':tid,'source_fingerprint':fp,'findings':[],'test_evidence_ref':ref}
            view={'report':report,'task_id':tid,'preparation_execution_id':'fixture'}
            checkpoint=(None,{'expires_at':'2099-01-01T00:00:00Z'},None,tid,{},None,{},candidate)
            manual={cat:{'status':'passed','reviewed_evidence':'Specific disposable fixture evidence',
                         'rationale':'Independent fixture judgment for the exact category.'}
                    for cat in ('contracts','traceability','permission','architecture','security','coverage')}
            with patch.object(qc,'quality_report',return_value=view),patch.object(qc,'checkpoint',return_value=checkpoint):
                with self.assertRaisesRegex(ValueError,'all_independent_category'):
                    qc.prepare_quality(root,sid,'Human',{})
                with self.assertRaisesRegex(ValueError,'independent_human_owner_required'):
                    qc.prepare_quality(root,sid,'quality',manual)
                with self.assertRaisesRegex(ValueError,'independent_category_review_incomplete'):
                    qc.prepare_quality(root,sid,'Human',{**manual,'security':{**manual['security'],'status':'blocked'}})
                review=qc.prepare_quality(root,sid,'Human',manual)
                self.assertEqual(evaluate_quality_gate(review['request'])['status'],'passed')
                self.assertTrue(review['request']['coverage_applicable'])
                artifacts={ref:test.read_bytes(),review['artifact_ref']:qc.encode(review['artifact'])}
                self.assertEqual(review['approval']['fingerprint'],assessment_fingerprint(review['request'],artifacts))
                self.assertFalse((candidate/review['artifact_ref']).exists())
                report['findings']=[{'code':'potential_sensitive_content'}]
                with self.assertRaisesRegex(ValueError,'unresolved_preparation_findings'):
                    qc.prepare_quality(root,sid,'Human',manual)

    def test_wrong_endorsement_digest_has_no_writes(self):
        from contextlib import nullcontext
        with patch.object(qc,'locked',return_value=nullcontext()),patch.object(qc,'build',return_value={'stage':'quality'}),patch.object(qc,'write_immutable') as write:
            with self.assertRaisesRegex(ValueError,'reviewed_quality_digest_mismatch'):
                qc.endorse(ROOT,'fixture','quality','Human','wrong')
            write.assert_not_called()

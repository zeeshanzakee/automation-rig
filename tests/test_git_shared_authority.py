"""Linked worktree common directory identity is not its mutation destination."""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
import tempfile
import subprocess
from engine.operation_authority import _shared_git_identity

class SharedGitIdentityTests(TestCase):
    def test_exact_story_worktrees_and_protected_paths(self):
        with tempfile.TemporaryDirectory() as td:
            base=Path(td).resolve();controller=base/'rig';controller.mkdir()
            trees=base/'trees';trees.mkdir()
            def g(path,*args):
                return subprocess.check_output(['git','-C',str(path),*args],stderr=subprocess.DEVNULL,text=True).strip()
            g(controller,'init','-b','main')
            g(controller,'-c','user.name=Fixture','-c','user.email=f@invalid','commit','--allow-empty','-m','Initial')
            candidate=trees/'candidate';integration=trees/'integration';unrelated=trees/'unrelated'
            task='RIG-0007.9';branch='rig/rig-build/implementation/rig-0007-9'
            int_branch='rig/rig-build/integration/rig-0007-9'
            g(controller,'worktree','add','-b',branch,str(candidate))
            g(controller,'worktree','add','-b',int_branch,str(integration))
            g(controller,'worktree','add','-b','rig/other',str(unrelated))
            ident=g(controller,'rev-parse','--path-format=absolute','--git-common-dir')
            def spec(target,kind):
                return {'target_path':str(target),'backlog_id':task,'workspace_id':'rig-build','workspace_type':kind}
            record=SimpleNamespace(task={'workflow':{'id':'engineering_story'},'input':{'worktree':spec(candidate,'implementation'),'integration':spec(integration,'integration')}})
            context={'task_id':task,'effect':'fixture','state_store':SimpleNamespace(get_execution_by_key=lambda k:record)}
            def check(tool,scope):return _shared_git_identity(scope,tool,tool,controller,trees,context)
            s={'path':str(candidate),'branch':branch,'repository_id':ident}
            self.assertTrue(check('git.stage',s))
            self.assertTrue(check('git.commit',{'repository_path':str(candidate),'branch':branch,'repository_id':ident}))
            self.assertTrue(check('git.merge',{'target_path':str(integration),'branch':int_branch,'repository_id':ident}))
            self.assertFalse(check('git.stage',{**s,'path':str(controller),'branch':'main'}))
            self.assertFalse(check('git.stage',{**s,'path':str(unrelated),'branch':'rig/other'}))
            self.assertFalse(check('git.stage',{**s,'branch':int_branch}))
            self.assertFalse(check('git.stage',{**s,'repository_id':str(controller)}))
            self.assertFalse(check('git.merge',{'target_path':str(candidate),'branch':branch,'repository_id':ident}))
            self.assertFalse(_shared_git_identity(s,'git.stage','filesystem.write',controller,trees,context))

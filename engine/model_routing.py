"""Pure routing recommendations; never authorises or invokes a provider.

All inputs must be supplied by the trusted caller from validated task metadata,
provider capabilities and the actual remaining budget, not model output.
"""
from __future__ import annotations
from dataclasses import dataclass, asdict
from typing import Mapping

PROFILES = ('luna', 'sol', 'astra')
DIMENSIONS = ('scope', 'architecture', 'dependencies', 'security', 'implementation', 'testing', 'operations')
AGENTS = ('adam','mary','aharon','david','idris','noah','solomon','moshe','khwarizmi','sarratum')
VALIDATION_FAILURES = frozenset({'schema_invalid','compilation_failed','functional_test_failed','acceptance_failed','context_exceeded'})
PROVIDER_FAILURES = frozenset({'provider_unavailable','rate_limited'})

@dataclass(frozen=True)
class Factors:
    affected_files: int
    components: int
    dependency_count: int
    architecture: int  # 0 none, 1 internal, 2 interface, 3 cross-component, 4 contract, 5 platform
    security: int      # 0 none through 5 critical; trusted classification
    implementation: int
    testing: int
    operations: int

@dataclass(frozen=True)
class Model:
    profile: str
    provider: str
    model: str
    transport: str
    billing: str
    capabilities: tuple[str, ...]
    max_input_tokens: int
    max_output_tokens: int
    max_seconds: int
    available: bool
    authorised: bool
    # Conservative upper bound, integer minor units in the budget currency.
    max_cost_minor: int | None = None
    currency: str | None = None

@dataclass(frozen=True)
class Budget:
    invocations: int
    input_tokens: int
    output_tokens: int
    seconds: int
    retries: int = 0
    cost_minor: int = 0
    currency: str = 'AUD'
    allow_paid_api: bool = False

@dataclass(frozen=True)
class Request:
    task_id: str
    agent_id: str
    operation: str
    factors: Factors
    required_capabilities: tuple[str, ...]
    input_tokens: int
    output_tokens: int
    seconds: int
    deterministic_available: bool = False
    attempt: int = 1
    previous: tuple[str, str, str] | None = None  # provider/model/transport
    failures: tuple[str, ...] = ()
    override_profile: str | None = None
    override_provider: str | None = None
    override_model: str | None = None


def _natural(n):
    return type(n) is int and n >= 0


def assess_complexity(factors: Factors, policy: Mapping) -> tuple[int, int]:
    f = asdict(factors)
    if not all(_natural(n) for n in f.values()) or any(f[k]>5 for k in ('architecture','security','implementation','testing','operations')):
        raise ValueError('invalid_complexity_factors')
    weights = policy['weights']
    thresholds = policy['thresholds']
    if set(weights)!=set(DIMENSIONS) or not all(_natural(v) for v in weights.values()) or sum(weights.values())!=100:
        raise ValueError('invalid_complexity_weights')
    if len(thresholds)!=3 or not all(type(x) is int for x in thresholds) or not 0<thresholds[0]<thresholds[1]<thresholds[2]<=100:
        raise ValueError('invalid_complexity_thresholds')
    values = dict(scope=min(5, (f['affected_files']+1)//2), architecture=max(f['architecture'],min(5,max(0,f['components']-1))),
                  dependencies=min(5,f['dependency_count']), security=f['security'], implementation=f['implementation'],
                  testing=f['testing'], operations=f['operations'])
    # Integer arithmetic and no stochastic or network dependencies.
    score = sum(weights[k]*values[k] for k in DIMENSIONS)//5
    tier = max(sum(score>=t for t in thresholds),3 if max(values['architecture'],values['security'])>=4 else 0)
    return score,tier


def select_model(request: Request, policy: Mapping, machine: tuple[Model, ...], budget: Budget) -> dict:
    """Return a recommendation, never a grant. Revalidate at invocation time."""
    r=request
    if r.agent_id not in AGENTS or not r.task_id or not r.operation or not all(_natural(x) for x in (r.input_tokens,r.output_tokens,r.seconds,r.attempt,budget.invocations,budget.input_tokens,budget.output_tokens,budget.seconds,budget.retries,budget.cost_minor)) or r.attempt<1 or r.seconds<1:
        raise ValueError('invalid_routing_request')
    if (not isinstance(r.required_capabilities,tuple) or not all(isinstance(c,str) and c for c in r.required_capabilities)
            or not isinstance(r.failures,tuple) or not all(isinstance(f,str) and f for f in r.failures)
            or (r.previous is not None and (not isinstance(r.previous,tuple) or len(r.previous)!=3 or not all(isinstance(s,str) and s for s in r.previous)))):
        raise ValueError('invalid_routing_evidence')
    if any(type(x) is not bool for x in (r.deterministic_available,budget.allow_paid_api)):
        raise ValueError('invalid_routing_flags')
    score,tier=assess_complexity(r.factors,policy)
    matrix=policy['agents'][r.agent_id]
    if len(matrix)!=4 or any(x not in (*PROFILES,'deterministic') for x in matrix):
        raise ValueError('invalid_agent_policy')
    decision={'task_id':r.task_id,'agent_id':r.agent_id,'operation':r.operation,'policy_version':policy['version'],
              'complexity_score':score,'complexity_tier':f'C{tier}','attempt':r.attempt,'reason_codes':[],
              'selected':None,'approval_required':False,
              'invocation_budget':{'max_input_tokens':r.input_tokens,'max_output_tokens':r.output_tokens,'timeout_seconds':r.seconds}}
    def out(status,reason,model=None,approval=False):
        return {**decision,'decision':status,'reason_codes':[reason], 'selected':asdict(model) if model else None,'approval_required':approval}
    if r.attempt>1:
        if not r.previous or not r.failures:raise ValueError('retry_evidence_required')
        if not set(r.failures)<=VALIDATION_FAILURES|PROVIDER_FAILURES:
            return out('defer_task','NON_MODEL_FAILURE')
        if budget.retries<1:return out('request_budget_extension','RETRY_LIMIT',approval=True)
    elif r.previous or r.failures:raise ValueError('unexpected_retry_evidence')
    if r.deterministic_available and r.attempt==1 and not any((r.override_profile,r.override_provider,r.override_model)):
        return out('execute_deterministically','REGISTERED_DETERMINISTIC_CAPABILITY')
    if budget.invocations<1 or r.input_tokens<1 or r.output_tokens<1 or r.input_tokens>budget.input_tokens or r.output_tokens>budget.output_tokens or r.seconds>budget.seconds:
        return out('request_budget_extension','INSUFFICIENT_SESSION_BUDGET',approval=True)
    profile=matrix[tier]
    minimum=0 if profile=='deterministic' else PROFILES.index(profile)
    if tier==3:minimum=2
    if r.override_profile is not None:
        if r.override_profile not in PROFILES:raise ValueError('invalid_override_profile')
        if PROFILES.index(r.override_profile)<minimum:return out('reject_execution','OVERRIDE_BELOW_REQUIRED_CAPABILITY')
        minimum=PROFILES.index(r.override_profile)
    identities=[(m.provider,m.model,m.transport) for m in machine]
    if len(set(identities))!=len(identities):raise ValueError('duplicate_model_identity')
    eligible=[]
    for m in machine:
        if not m.provider or not m.model or m.profile not in PROFILES or m.transport not in {'cli','api','local'} or m.billing not in {'subscription','metered','local'} or not all(_natural(x) for x in (m.max_input_tokens,m.max_output_tokens,m.max_seconds)) or type(m.available) is not bool or type(m.authorised) is not bool:
            raise ValueError('invalid_machine_model')
        if not isinstance(m.capabilities,tuple) or not all(isinstance(c,str) and c for c in m.capabilities):raise ValueError('invalid_machine_model')
        if not m.available or not m.authorised or PROFILES.index(m.profile)<minimum:continue
        if r.override_profile and m.profile!=r.override_profile:continue
        if r.override_provider and m.provider!=r.override_provider:continue
        if r.override_model and m.model!=r.override_model:continue
        if not set(r.required_capabilities)<=set(m.capabilities):continue
        if r.input_tokens>m.max_input_tokens or r.output_tokens>m.max_output_tokens or r.seconds>m.max_seconds:continue
        if m.transport=='api' or m.billing=='metered':
            if not budget.allow_paid_api or not _natural(m.max_cost_minor) or m.currency!=budget.currency or m.max_cost_minor>budget.cost_minor:continue
        eligible.append(m)
    # Prefer lowest sufficient tier, non-metered transport, then declared stable identities.
    eligible.sort(key=lambda m:(PROFILES.index(m.profile),m.billing=='metered',m.max_cost_minor if m.max_cost_minor is not None else 0,m.provider,m.model,m.transport))
    if not eligible:return out('await_provider_availability','NO_ELIGIBLE_MODEL')
    if r.attempt==1:return out('execute','LOWEST_ELIGIBLE_PROFILE',eligible[0])
    previous=next((m for m in machine if (m.provider,m.model,m.transport)==r.previous),None)
    if previous is None:return out('defer_task','PREVIOUS_MODEL_UNKNOWN')
    # Escalation is always a proposal, never implied authorisation.
    if set(r.failures)&PROVIDER_FAILURES:
        alternative=next((m for m in eligible if m.provider!=previous.provider),None)
        return out('request_provider_change','PROVIDER_FAILURE',alternative,True) if alternative else out('await_provider_availability','NO_ALTERNATIVE_PROVIDER')
    stronger=next((m for m in eligible if m.provider==previous.provider and PROFILES.index(m.profile)>PROFILES.index(previous.profile)),None)
    if stronger:return out('request_model_upgrade','VALIDATION_FAILURE',stronger,True)
    alternate=next((m for m in eligible if m.provider!=previous.provider and PROFILES.index(m.profile)>=PROFILES.index(previous.profile)),None)
    if alternate:return out('request_provider_change','VALIDATION_FAILURE_ALTERNATIVE',alternate,True)
    same=next((m for m in eligible if (m.provider,m.model,m.transport)==r.previous),None)
    if same and 'context_exceeded' not in r.failures:return out('retry_same_model','CORRECTIVE_RETRY',same)
    return out('defer_task','NO_SUITABLE_RETRY')


def request_from_task(task: Mapping, *, agent_id, operation, required_capabilities, input_tokens, output_tokens, seconds,
                      deterministic_available=False, attempt=1, previous=None, failures=()):
    """Derive conservative structured factors from canonical task fields.

    The engine caller must verify the task comes from the authoritative backlog
    and that any owner override is authorised. No free-text classification.
    """
    from pathlib import PurePosixPath
    files=task.get('files_to_modify',[])
    if not isinstance(files,list) or not files or any(not isinstance(p,str) or PurePosixPath(p).is_absolute() or '..' in PurePosixPath(p).parts for p in files):
        raise ValueError('canonical_edit_scope_required')
    deps=task.get('dependencies',[])
    if not isinstance(deps,list):raise ValueError('invalid_dependencies')
    paths=[PurePosixPath(p) for p in files]
    components={p.parts[0] for p in paths if p.parts[0]!='tests'}
    security_names={'permissions.py','grants.py','approvals.py','candidate_isolation.py','operation_authority.py','ai_gateway.py','process.py','runtime_paths.py','task_claims.py'}
    security=4 if any(p.name in security_names or p.parts[0]=='providers' for p in paths) else 0
    architecture=4 if any(p.parts[0] in {'contracts','governance'} for p in paths) else 2 if len(components)>1 else 1
    operations=3 if any(p.name in {'runtime.py','self_build.py','setup.py','git_lifecycle.py'} or p.parts[0]=='monitoring' for p in paths) else 0
    testing=min(5,sum(p.parts[0]=='tests' for p in paths))
    implementation=min(5,max(1,len(components)+len(files)//4))
    factors=Factors(len(files),len(components),len(deps),architecture,security,implementation,testing,operations)
    override=task.get('execution_policy',{}).get('agent_overrides',{}).get(agent_id,{})
    return Request(task['id'],agent_id,operation,factors,tuple(required_capabilities),input_tokens,output_tokens,seconds,
                   deterministic_available,attempt,previous,tuple(failures),override.get('profile'),override.get('provider'),override.get('model'))


def load_machine_models(mapping, provider_config):
    """Intersect an operator-maintained inventory with the existing provider policy.

    Availability is observed by the trusted host caller; a local mapping is not
    proof of authentication or authority. The gateway remains the effect boundary.
    """
    if not isinstance(mapping,list):raise ValueError('invalid_machine_inventory')
    mode=provider_config.get('execution_mode','auto')
    if mode not in {'auto','cli_only','api_only'}:raise ValueError('invalid_execution_mode')
    result=[]
    for row in mapping:
        if not isinstance(row,Mapping) or not isinstance(row.get('capabilities'),(list,tuple)) or any(not isinstance(c,str) or not c for c in row['capabilities']):
            raise ValueError('invalid_machine_inventory')
        model=Model(**{**row,'capabilities':tuple(row['capabilities'])})
        provider=provider_config['providers'].get(model.provider,{})
        transport=provider.get('transports',{}).get(model.transport,{})
        spec=provider.get('models',{}).get(model.model)
        if not isinstance(spec,dict) or not provider.get('enabled') or not transport.get('enabled'):continue
        if mode in {'cli_only','api_only'} and model.transport!=mode.removesuffix('_only'):continue
        if not all(_natural(n) for n in (model.max_input_tokens,model.max_output_tokens,model.max_seconds)):raise ValueError('invalid_machine_model')
        if 'capabilities' in spec:
            declared=spec['capabilities']
            if not isinstance(declared,list) or any(not isinstance(c,str) or not c for c in declared):raise ValueError('invalid_model_capabilities')
            model=Model(**{**asdict(model),'capabilities':tuple(c for c in model.capabilities if c in declared)})
        if spec.get('transport_only',model.transport)!=model.transport or spec.get('requires_separate_authorization'):continue
        limits={**asdict(model),'max_input_tokens':min(model.max_input_tokens,spec.get('max_input_tokens',0)),
                'max_output_tokens':min(model.max_output_tokens,spec.get('max_output_tokens',0)),
                'max_seconds':min(model.max_seconds,spec.get('max_timeout_seconds',model.max_seconds))}
        if spec.get('billing_type',model.billing)!=model.billing:continue
        result.append(Model(**limits))
    return tuple(result)


def main(argv=None):
    import argparse,json
    from pathlib import Path
    from engine.runtime_paths import shared_state_root
    root=Path(__file__).resolve().parents[1]
    p=argparse.ArgumentParser(description='Owner-side routing preview; never invokes or approves models')
    p.add_argument('request',type=Path);p.add_argument('--inventory',type=Path,default=shared_state_root(root)/'model-inventory.json')
    a=p.parse_args(argv)
    try:
        raw=json.loads(a.request.read_text());r=raw['request'];r['factors']=Factors(**r['factors'])
        for key in ('required_capabilities','failures','previous'):
            if key in r and r[key] is not None:r[key]=tuple(r[key])
        inventory=a.inventory.resolve(strict=True)
        if not inventory.is_relative_to(shared_state_root(root)) or a.inventory.is_symlink() or inventory.stat().st_mode&0o077:
            raise ValueError('machine_inventory_must_be_private_and_external')
        result=select_model(Request(**r),json.loads((root/'config/model-routing.json').read_text()),
            load_machine_models(json.loads(inventory.read_text()),json.loads((root/'config/providers.json').read_text())),Budget(**raw['budget']))
        print(json.dumps(result,indent=2));return 0
    except (ValueError,TypeError,KeyError,OSError) as exc:
        print(json.dumps({'decision':'reject_execution','reason':type(exc).__name__}));return 2

if __name__=='__main__':raise SystemExit(main())

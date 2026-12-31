import {views,validateSnapshot} from './dashboard.mjs';
import {coverage} from './core.mjs';

export const routes={requirements:'architecture',capabilities:'agents',operations:'execution',governance:'risk',control:'owner'};
export const legacy=id=>Object.keys(routes).find(k=>routes[k]===id)||id;
export function snapshot(data,usage,revision,limited=false,stale=false){
 const projects=data.projects, central=data.mode==='central'&&!limited;
 if(!central&&projects.length!==1)throw Error('Select one available workspace');
 const manifest=projects[0]?.manifest;
 const scope=central?{id:'@operations',kind:'operations',label:'All workspaces'}:
    {kind:'workspace',id:manifest.id,label:manifest.name||manifest.id};
 const evidence='/api/intelligence · '+data.generated_at;
 const source={kind:'engineering',evidence};
 const economy={kind:'ai_usage',evidence:'/api/observability · UTC'};
 const pages=Object.fromEntries(views.filter(([key])=>central||key!=='usage')
    .map(([id,title])=>[id,{title,description:'',metrics:[],charts:[],tables:[]}]));
 function metric(page,id,label,value,unit='',meta=source){
    pages[page].metrics.push({...meta,id,label,value,unit,availability:value===null?'unknown':'available'});
 }
 function chart(page,family,caption,rows,extra={}){
    if(rows.length)pages[page].charts.push({...source,id:page+family,caption,family,rows,...extra});
 }
 function table(page,id,title,rows,keys,meta=source){
    if(!rows.length)return;
    const seen=new Map();
    pages[page].tables.push({...meta,id,title,columns:keys.map(key=>({key:key==='id'?'reference':key,label:key.replaceAll('_',' ')})),
     rows:rows.map(r=>{
       const key=JSON.stringify([id,r.workspace,r.record,r.execution_id,r.id??r.session_id??r.sequence??r.day,r.agent]);
       const duplicate=seen.get(key)||0;seen.set(key,duplicate+1);
       return {...r,...meta,reference:r.id??null,id:key+'/'+duplicate};
     })});
 }
 const list=key=>projects.flatMap(p=>(p[key]||[]).map(r=>({...r,workspace:p.manifest.id})));
 const leaves=list('backlog'),valid=projects.length>0&&projects.every(p=>p.kpi.available);
 const count=key=>valid?projects.reduce((n,p)=>n+p.kpi[key],0):null;
 const total=count('leaf_tasks'),verified=count('declared_verified');
 const releases=list('releases').map(r=>{
    const ok=r.unresolved_refs?.length===0&&Number.isSafeInteger(r.linked_leaves)&&Number.isSafeInteger(r.verified_leaves);
    return {...source,id:r.workspace+'/'+r.id,title:r.title||r.id,status:r.status||'Unknown',
      evidence:r.workspace+' · '+r.id,linked:ok?r.linked_leaves:null,verified:ok?r.verified_leaves:null};
 });
 const agents=(central?data.agents||[]:[]).map(r=>({...source,id:r.id,name:r.name||r.id,role:r.role||r.id,
      status:r.manifest_status||"Unknown",registered:r.active_skills.length,authority:r.runtime_authorisation}));
 const counts=new Map();
 for(const r of leaves)counts.set(r.status||'unknown',(counts.get(r.status||'unknown')||0)+1);
 const allocation=valid?[...counts].map(([label,value])=>({...source,id:label,label,value})):[];
 const exceptions=leaves.filter(r=>r.status==='blocked'||r.unverified_dependencies?.length)
    .map(r=>({...source,id:r.workspace+'/'+r.id,title:r.title||r.id,route:'delivery',
       description:r.status==='blocked'?'Blocked':r.unverified_dependencies.join(', '),severity:r.status==='blocked'?'exception':'attention'}));
 metric('overview','verified','Declared verified',valid?coverage(verified,total):null,'percent');
 metric('overview','total','Leaf tasks',total);
 metric('overview','deps','With unverified dependencies',count('blocked_dependencies'));
 pages.overview.description='Declared status only. Independent acceptance is separate.';
 table('overview','scope','Workspace evidence',projects.map(p=>({id:p.manifest.id,...p.kpi})),['id','leaf_tasks','declared_verified','blocked_dependencies']);
 chart('delivery','B','Release coverage · first 18 in catalogue order',releases.slice(0,18).map(r=>({id:r.id,label:r.title,numerator:r.verified,denominator:r.linked})));
 chart('delivery','D','Leaf allocation by status',allocation.length<=8?allocation:[],{semantics:'allocation',unit:'tasks'});
 table('delivery','work','Backlog',leaves,['workspace','id','title','status','owner','priority']);
 table('delivery','release','Releases',releases,['id','title','verified','linked','status']);
 const nodes=new Map(),edges=[];
 for(const p of projects){
   const known=new Map(p.backlog.map(r=>[r.id,r]));
   for(const r of p.backlog)for(const dep of new Set(r.dependencies||[])){
     if(!known.has(dep)||dep===r.id||edges.length>=100)continue;
     const from=p.manifest.id+'/'+dep,to=p.manifest.id+'/'+r.id;
     if(nodes.size+Number(!nodes.has(from))+Number(!nodes.has(to))>18)continue;
     for(const id of [from,to])nodes.set(id,{id,label:id});
     edges.push({from,to,kind:'prerequisite',evidenceRef:to+'/dependencies'});
   }
 }
 chart('architecture','C','Explicit prerequisites · up to 18 nodes',[...nodes.values()],{edges});
 table('architecture','requirements','Requirements',list('requirements'),['workspace','id','title','status']);
 const tree=new Map(),membership=[];
 for(const r of leaves){
   if(!r.parent_id||tree.size>=29)continue;
   const from='parent/'+r.workspace+'/'+r.parent_id,to=r.workspace+'/'+r.id;
   tree.set(from,{id:from,label:r.parent_id});tree.set(to,{id:to,label:r.id});
   membership.push({from,to,kind:'membership',evidenceRef:to+'/parent_id'});
 }
 chart('analytics','G','Recorded membership · up to 30 nodes',[...tree.values()],{edges:membership});
 table('analytics','engineering','Engineering measures · declared data',list('measures'),['workspace','definition','numerator','denominator','ratio','status','source']);
 table('analytics','epics','Epic evidence',list('epics'),['workspace','id','title','linked_leaves','verified_leaves']);
 chart('agents','H','Agent-enabled skills · authority separate',agents.slice(0,18).map(a=>({id:a.id,label:a.name,value:a.registered,unit:'skills'})));
 table('agents','roles','Registered agents',agents,['name','role','registered','authority']);
 chart('quality','A','Evidence references · not an acceptance verdict',valid?[{id:'refs',label:'Referenced',numerator:count('evidence_referenced'),denominator:total}]:[]);
 table('quality','tests','Historical tests · current source unverified',list('test_runs').map(r=>({
   workspace:r.workspace,id:r.test_run_id||r.record,task:r.task_id,finished:r.finished_at,
   status:r.result?.outcome,passed:r.result?.passed_count??null,total:r.result?.total_count??null,
   junit_digest_matches:r.junit_digest_matches,record:r.record})),
   ['workspace','id','task','finished','status','passed','total','junit_digest_matches','record']);
 table('quality','trace','Traceability',list('traceability'),['workspace','id','requirement_ref','backlog_ref','test_refs','status']);
 table('quality','gates','Recorded quality gates',list('quality_gates'),['workspace','id','title','status','evidence_refs']);
 table('architecture','interfaces','Interfaces',list('interfaces'),['workspace','id','title','type','status']);
 table('architecture','components','Components',list('components'),['workspace','id','title','type','status']);
 table('risk','observations','Delivery observations',list('observations'),['workspace','id','title','classification','status','backlog_ref']);
 chart('risk','F','Recorded states · first 10 workspaces and 6 states',projects.slice(0,10).flatMap(p=>[...counts.keys()].slice(0,6).map(column=>({
    id:p.manifest.id+'/'+column,label:p.manifest.id+' · '+column,row:p.manifest.id,column,value:p.kpi.available?(p.kpi.status_counts[column]??0):null}))));
 table('risk','exceptions','Review queue',exceptions,['title','description','severity']);
 table('execution','git','Local worktrees',projects.map(p=>({id:p.manifest.id,...p.git})),['id','branch','head','status','tracked_changes']);
 if(central){
    const audit=data.priority_audit;
    const review=data.criterion_review;
    if(review?.counts){
      for(const key of ['direct','partial','unproven','external'])metric('analytics','coverage-'+key,'Engineering coverage · '+key,review.counts[key]??0,'criteria');
      table('analytics','criteria','Commissioning evidence by criterion · independent acceptance pending',review.rows,
        ['id','status','lifecycle','dependencies','test_references']);
    }
    metric('analytics','open','Open Rig P0 and P1',audit?.open??null,'tasks');
    table('analytics','priorities','Open Rig priorities · guidance only',audit?.items||[],
      ['id','priority','owner','title','status','dependencies','test_refs','referenced','action']);
    table('execution','sessions','Sessions',data.sessions||[],['session_id','active_task_id','phase','status','reason_code']);
    table('execution','claims','Recorded claims · remote freshness unknown',(data.sessions||[]).filter(r=>r.claim?.task_id).map(r=>r.claim),
      ['task_id','session_id','machine_id','feature_branch','status','commit','base_commit','acquired_at']);
    table('execution','events','Recent events',data.events||[],['sequence','timestamp','project_id','event_type']);
    table('agents','commission','Commissioning evidence',data.commissioning?.roles||[],['id','name','task','status','external_publication','native_acceptance']);
    const days=usage?.usage_status==='available'?usage.daily:[];
    metric('usage','attempts','Provider attempts',usage?.usage_status==='available'?usage.overall.attempts:null,'attempts',economy);
    chart('usage','E','Reported daily attempts · latest 40 UTC days',days.slice().sort((a,b)=>a.day_utc.localeCompare(b.day_utc)).slice(-40).map(d=>({id:d.day_utc,label:d.day_utc,date:d.day_utc,value:d.overall.attempts})),{...economy,unit:'attempts'});
    table('usage','daily','Usage by agent',days.flatMap(d=>Object.entries(d.agents).map(([agent,a])=>({
       day:d.day_utc,agent,attempts:a.attempts,input:a.metrics?.input_tokens?.known_total??null,output:a.metrics?.output_tokens?.known_total??null,
       unknown_input:a.metrics?.input_tokens?.unknown_attempts??null,unknown_output:a.metrics?.output_tokens?.unknown_attempts??null,
       reported_costs:a.cost_by_currency&&Object.keys(a.cost_by_currency).length?a.cost_by_currency:null,unknown_costs:a.unknown_cost_attempts??null}))),
       ['day','agent','attempts','input','output','unknown_input','unknown_output','reported_costs','unknown_costs'],economy);
 }
 return validateSnapshot({schema:'sarratum.dashboard/v2',scope,revision,source:evidence,
    freshness:stale||projects.some(p=>p.backlog_source?.freshness==='stale')?'stale':valid?'current':'unavailable',views:pages,agents,allocation,releases,exceptions});
}

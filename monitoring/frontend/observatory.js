"use strict";
const $=id=>document.getElementById(id);
const make=(tag,text,cls)=>{const e=document.createElement(tag);if(text!==undefined)e.textContent=String(text);if(cls)e.className=cls;return e};
const append=(p,...children)=>{for(const c of children)p.append(c);return p};
let data=null,usage=null,config=null,view="overview",workspace="",busy=false,queued=false,refreshTimer,token="",requestDigest="",source=null;
let currentSignature="", connectionState="connecting", lastRead=0, pendingRender=false;
const tableState=new Map();
const initial=new URL(location.href).searchParams;
let requestedWorkspace=initial.get("workspace")||"";
let deepRecord=initial.has("record")?{table:initial.get("table"),id:initial.get("record"),scope:initial.get("recordScope")||""}:null;
const root=document.documentElement;
const living=$("living");
let surface,adapter,version=0,stageScope,canvasSignature="",scopeOptions=[];
const native=document.createElement("section");
native.className="rig-native";
if(living){native.append($("notice"),$("filters"),$("panels"),$("detail"));$("legacy").append(native)}
function canvasRoute(key){
 const next=adapter.legacy(key);
 if(view!==next){view=next;deepRecord=null;for(const k of ["query","status-filter","release-filter"])$(k).value=""}
 syncURL();
 if(view==="usage"&&!usage)queue();
}
function island(slot,{view:page}){
 const key=adapter.legacy(page);
 view=key;
 if(["control","conversation"].includes(key)){
   slot.append(native);
 }else{
   const detail=make("details"),summary=make("summary","Source records and operational details");
   detail.open=Boolean(deepRecord);
   detail.append(summary,native);slot.append(detail);
 }
 render();
 return ()=>{if($("detail").open)$("detail").close();$("legacy").append(native)};
}
async function reconcile(signature,stale=false){
 const pinned=workspace;
 const [{mountDashboard},module]=await Promise.all([import("/assets/canvas/dashboard.mjs"),import("/assets/canvas/adapter.mjs")]);
 if(pinned!==workspace||!data)return;
 adapter=module;
 const snap=adapter.snapshot(data,usage,++version,!!workspace,stale);
 const scope=snap.scope.kind+"/"+snap.scope.id;
 scopeOptions.splice(0,scopeOptions.length,...(data.mode==="central"?[{id:"@operations",label:"All workspaces"},...data.workspaces.map(r=>({id:r.id,label:r.name||r.id}))]:[]));
 if(!surface){
    const target=adapter.routes[view]||view;
    surface=mountDashboard(living,{snapshot:snap,scopes:scopeOptions,mountNative:island,onNavigate:canvasRoute,onScopeChange:id=>{
       if($("detail").open)$("detail").close();
       living.hidden=true;token="";requestDigest="";lastRoom=null;tableState.clear();
       $("workspace").value=id==="@operations"?"":id;$("workspace").onchange();
    }});
    if(target!=="overview"&&(snap.scope.kind==="operations"||!["usage","owner","conversation"].includes(target)))surface.navigate(target);
 }else if(scope!==stageScope){surface.replaceScope(snap)}
 else if(signature!==canvasSignature||stale){
   surface.update(snap);
   if(!["control","conversation"].includes(view)&&!$("detail").open&&!native.contains(document.activeElement))render();
 }
 stageScope=scope;canvasSignature=stale?"":signature;living.hidden=false;
}

if ($("still")) $("still").onchange=()=>{root.dataset.motion=$("still").checked?"still":"normal"};
function setPresentation(mode,theme){
 root.dataset.presentation=["inspector","operational"].includes(mode)?mode:"contemplative";
 root.dataset.mode=root.dataset.presentation;
 root.dataset.theme=theme==="luminous"?"luminous":"nocturnal";
 $("presentation").value=root.dataset.presentation;$("theme").value=root.dataset.theme;
}
function syncURL(record=null){
 const url=new URL(location.href);url.search="";if(!living)url.searchParams.set("classic","1");
 for(const [k,v] of Object.entries({view,workspace,presentation:root.dataset.presentation,theme:root.dataset.theme}))if(v)url.searchParams.set(k,v);
 if(record)for(const [k,v] of Object.entries({table:record.table,record:record.id,recordScope:record.scope}))url.searchParams.set(k,v||"");
 history.replaceState(null,"",url);
}
function connection(state,label){connectionState=state;$("connection").dataset.state=state;$("connection").textContent=label}
function acceptedActivity(e){
 if(!surface||workspace||living.hidden||stageScope!=="operations/@operations")return;
 try{
  const r=JSON.parse(e.data);
  const safe=s=>typeof s==="string"&&/^[a-zA-Z0-9_.:-]{1,128}$/.test(s);
  if(!Number.isSafeInteger(r.sequence)||String(r.sequence)!==e.lastEventId||r.event_type!==e.type||
     ![r.event_id,r.correlation_id,r.actor_id,r.task_id].every(safe)||r.event_id===r.correlation_id)return;
  surface.notifyEvent({scopeKind:"operations",scopeId:"@operations",id:r.event_id,from:r.actor_id,to:r.task_id,
      label:e.type,evidence:"Event "+r.sequence+" · "+r.correlation_id});
 }catch{/* The subsequent reconciled read remains authoritative. */}
}
function eventTime(e){$("event-time").textContent="Last stream event received "+new Date().toLocaleTimeString()+(e.lastEventId?" · sequence "+e.lastEventId:"")}
function staleLabel(){if(lastRead&&Date.now()-lastRead>45000)$("timestamp").textContent="Stale snapshot · last read "+new Date(lastRead).toLocaleString()}

const views={
conversation:["Conversations","Discuss a workspace with Adam or a specialist."],
overview:["Delivery intelligence","Canonical progress and delivery risk across the selected workspaces."],
delivery:["Delivery & roadmap","Release and milestone gates, epic progress, dependencies and the authoritative backlog."],
requirements:["Requirements & architecture","Requirements readiness, traceability and actual delivery dependencies."],
capabilities:["Agents & capabilities","Registered agents, skills, tool activation and declared permissions."],
quality:["Quality & evidence","Retained test results, source freshness and quality evidence references."],
operations:["Execution & coordination","Native sessions, current ownership, remote claim receipts and local Git state."],
usage:["AI & efficiency","Central-only consumption; known totals remain separate from unknown attempts."],
governance:["Risk & release","Restoration obligations, defects, release gates and technical debt."],
analytics:["Engineering analytics","Measured observations and explicit gaps in historical engineering intelligence."],
control:["Owner console","Local native controls. Independent quality, merge, acceptance and release decisions remain separate."]};
const show=(title,description)=>{const el=make("section",undefined,"panel");append(el,make("h2",title));if(description)append(el,make("p",description,"sub"));return el};
const add=(title,description)=>{const el=show(title,description);$("panels").append(el);return el};
const fmt=v=>v===null||v===undefined||v===""?"Unavailable":Array.isArray(v)?v.join(", ")||"—":typeof v==="object"?JSON.stringify(v):String(v);
const badge=v=>make("span",fmt(v),"badge "+(["verified","passed","success","approved","available"].includes(v)?"good":["failed","blocked","denied","rejected"].includes(v)?"bad":"warn"));
const rowIdentity=(row)=>String(row.id??row.session_id??row.record??"");
function detail(row,tableName){
 const record={table:tableName,id:rowIdentity(row),scope:row.workspace||""};
 $("detail-title").textContent=row.title||row.name||row.id||"Record";
 $("detail-body").replaceChildren();const t=make("dl");
 for(const [k,v] of Object.entries(row))append(t,make("dt",k.replaceAll("_"," "),"sub"),make("dd",fmt(v)));
 $("detail-body").append(t);const link=make("a","Direct record link");syncURL(record);link.href=location.href;$("detail-body").append(link);
 if(!$("detail").open)$("detail").showModal();
}
$("detail").addEventListener("close",()=>{syncURL();if(pendingRender){pendingRender=false;render()}});


function table(parent,rows,cols){
 if(!rows.length){parent.append(make("p","No records returned; source unavailable or empty.","empty"));return}
 const title=parent.querySelector("h2")?.textContent||"Records";
 const key=[view,workspace,title].join("|");
 const state=tableState.get(key)||{page:0,sortKey:"",asc:true};tableState.set(key,state);
 const frame=make("div",undefined,"table-scroll"),t=make("table"),head=make("thead"),hr=make("tr"),body=make("tbody");
 frame.tabIndex=0;frame.setAttribute("role","region");frame.setAttribute("aria-label",title+" table scroll region");
 t.setAttribute("aria-label",title);
 let sorted=[...rows];const pager=make("div",undefined,"pagination"),prev=make("button","Previous"),next=make("button","Next"),info=make("span");
 function order(){sorted=[...rows];if(state.sortKey)sorted.sort((a,b)=>fmt(a[state.sortKey]).localeCompare(fmt(b[state.sortKey]),undefined,{numeric:true})*(state.asc?1:-1))}
 for(const [field,label] of cols){const th=make("th");th.scope="col";th.dataset.field=field;
  const btn=make("button",label,"record");btn.onclick=()=>{state.asc=state.sortKey===field?!state.asc:true;state.sortKey=field;state.page=0;order();draw()};th.append(btn);hr.append(th)}
 append(head,hr);append(t,head,body);frame.append(t);append(parent,frame,append(pager,prev,info,next));
 function draw(){state.page=Math.max(0,Math.min(state.page,Math.ceil(sorted.length/30)-1));body.replaceChildren();
  for(const th of hr.children){th.removeAttribute("aria-sort");if(th.dataset.field===state.sortKey)th.setAttribute("aria-sort",state.asc?"ascending":"descending")}
  for(const row of sorted.slice(state.page*30,state.page*30+30)){const tr=make("tr");for(const [field] of cols){const td=make("td");
   if(field==="status"||field==="manifest_status")td.append(badge(row[field]));
   else if(["id","session_id","record"].includes(field)){const b=make("button",fmt(row[field]),"record");b.onclick=()=>detail(row,title);td.append(b)}
   else td.textContent=fmt(row[field]);tr.append(td)}body.append(tr)}
  info.textContent=(state.page*30+1)+"–"+Math.min((state.page+1)*30,sorted.length)+" of "+sorted.length;
  prev.disabled=state.page===0;next.disabled=(state.page+1)*30>=sorted.length}
 prev.onclick=()=>{state.page--;draw()};next.onclick=()=>{state.page++;draw()};order();draw();
 if(deepRecord&&deepRecord.table===title){const match=rows.find(r=>rowIdentity(r)===deepRecord.id&&(r.workspace||"")===deepRecord.scope);
  if(match){deepRecord=null;detail(match,title)}}
}
const list=(k)=>data.projects.flatMap(p=>(p[k]||[]).map(r=>({...r,workspace:p.manifest.id})));
function filtered(rows){const q=$("query").value.toLowerCase(),s=$("status-filter").value,r=$("release-filter").value;return rows.filter(x=>(!q||JSON.stringify(x).toLowerCase().includes(q))&&(!s||x.status===s)&&(!r||x.release===r||x.release_ref===r))}
function bar(parent,counts){
 const entries=Object.entries(counts).filter(([_,v])=>Number.isFinite(v)&&v>=0),max=Math.max(1,...entries.map(x=>x[1]));
 if(!entries.length){parent.append(make("p","No measured records.","empty"));return}
 const b=make("div",undefined,"bars");b.setAttribute("aria-label","Exact observed counts");
 const alt=make("div",undefined,"bar-table"),t=make("table"),h=make("thead"),r=make("tr"),body=make("tbody");t.setAttribute("aria-label","Exact observed counts");
 for(const label of ["Record","Count"]){const th=make("th",label);th.scope="col";r.append(th)}h.append(r);append(t,h,body);alt.append(t);
 for(const [k,v] of entries){const track=make("div",undefined,"track"),fill=make("div",undefined,"fill");track.setAttribute("aria-hidden","true");fill.style.width=(100*v/max)+"%";track.append(fill);b.append(append(make("div",undefined,"bar-row"),make("span",k),track,make("span",v,"number")));body.append(append(make("tr"),make("td",k),make("td",v,"number")))}
 append(parent,b,alt)
}
function overviewHero(all,status,missing){
 const n=all.length,v=status.verified||0,known=!missing&&n>0,percent=known?Math.round(v/n*100):null;
 const section=make("section",undefined,"protagonist");section.setAttribute("aria-labelledby","outcome-title");
 const dial=make("div",undefined,"dial");dial.dataset.unknown=String(!known);if(known)dial.style.setProperty("--share",(v/n*100)+"%");
 const inner=make("div",undefined,"dial-inner");append(inner,make("div",known?percent+"%":"—","metric"),make("p",known?v+" / "+n+" leaf tasks":"Denominator unavailable","sub"));dial.append(inner);
 const copy=make("div",undefined,"outcome-content"),title=make("h2","Declared delivery progress");title.id="outcome-title";
 append(copy,title,make("p","A count of canonical leaf tasks marked verified, not a fresh independent acceptance verdict."));
 const blockers=missing?null:all.filter(x=>x.unverified_dependencies.length).length;
 const exception=make("div",undefined,"exception");append(exception,make("div",blockers??"—","number"),make("div","Tasks with unverified predecessors"));
 const route=make("div",undefined,"route-buttons");for(const [label,target] of [["Inspect delivery","delivery"],["Inspect evidence","quality"]]){const b=make("button",label);b.onclick=()=>navigate(target);route.append(b)}
 append(copy,exception,route);append(section,dial,copy);$("panels").append(section);
 const groups=new Map();
 for(const item of all){
   const key=item.owner||"Unassigned";
   if(!groups.has(key))groups.set(key,{owner:key,total:0,verified:0,blocked:0});
   const g=groups.get(key);g.total++;if(item.status==="verified")g.verified++;if(item.status==="blocked")g.blocked++;
 }
 if(groups.size){
   const plane=add("Delivery by owner","Declared leaf states in this scope. Joint owners stay together. Unknown ownership is unassigned.");
   const list=make("div",undefined,"sr-owners");plane.append(list);
   for(const g of [...groups.values()].sort((a,b)=>b.blocked-a.blocked||b.total-a.total)){
     const row=make("div"),meter=make("progress");meter.max=g.total;meter.value=g.verified;
     meter.setAttribute("aria-label",g.owner+" verified");
     append(row,make("span",g.owner),meter,make("span",g.verified+" / "+g.total+" verified · "+g.blocked+" blocked"));list.append(row)
   }
 }
}
function metrics(values){const grid=make("div",undefined,"grid");for(const [k,v,note] of values){const p=make("article",undefined,"panel");append(p,make("div",k,"kpi-label"),make("div",v,"metric"),make("div",note,"sub"));grid.append(p)}$("panels").append(grid)}
const common=[["id","ID"],["title","Title"],["status","Status"],["workspace","Workspace"]];
const backlogCols=[...common,["priority","Priority"],["owner","Owner"],["release","Release"],["unverified_dependencies","Unverified dependencies"]];
const gates=[...common,["verified_leaves","Verified"],["linked_leaves","Linked"],["unresolved_refs","Unresolved refs"]];
function gridtable(title,desc,rows,cols=common){table(add(title,desc),rows,cols)}
function render(){
 if(!data)return;pendingRender=false;
 $("view-title").textContent=views[view][0];$("view-description").textContent=views[view][1];
 $("filters").hidden=!["delivery","requirements","governance"].includes(view);
 $("panels").replaceChildren();
 const all=list("backlog"),req=list("requirements"),status=Object.create(null);for(const i of all)status[i.status]=(status[i.status]||0)+1;
 for(const [id,opts] of [["status-filter",[...new Set([...all,...req].map(x=>x.status).filter(Boolean))]],["release-filter",[...new Set(all.map(x=>x.release).filter(Boolean))]]]){const e=$(id),old=e.value;e.replaceChildren(new Option(id==="status-filter"?"All statuses":"All releases",""));opts.sort().forEach(v=>e.add(new Option(v,v)));e.value=opts.includes(old)?old:""}
 const missing=!data.projects.length||data.projects.some(p=>!p.kpi.available);const missingRequirements=!data.projects.length||data.projects.some(p=>!p.requirements_available||!p.kpi.available);
 if(!living&&(!missing || view==="usage") && ["overview","delivery","requirements","quality","governance","analytics","usage"].includes(view)){
   const region=make("div",undefined,"study-region");
   const current=view,scope=workspace,source=data;
   const rows=["delivery","requirements","governance"].includes(view)?filtered(all):all;
   const days=current==="usage"&&data.mode==="central"&&usage?.usage_status==="available"?usage.daily||[]:[];
   $("panels").append(region);
   import("/assets/study/surfaces.mjs").then(({paint})=>{
     if(region.isConnected&&scope===workspace&&current===view&&source===data)paint(region,current,rows,days)
   }).catch(()=>{region.textContent="Chart unavailable. See source records below."});
 }
 const gatesDesc="Declared native verification only; external delivery and independent acceptance are not inferred.";
 if(view==="overview"){
  const verified=status.verified||0;overviewHero(all,status,missing);metrics([["Leaf tasks",missing?"Unavailable":all.length,"Canonical backlog; no parent double-counting"],["Declared verified",missing?"Unavailable":verified,"Not a fresh acceptance verdict"],["Read scopes",data.projects.length,"Selected workspace records"]]);
  const pair=make("div",undefined,"two"),a=show("Work distribution","Canonical leaf states"),b=show("Workspace readiness","One row per discovered workspace");if(missing)a.append(make("p","One or more backlog sources unavailable; no complete distribution.","empty"));else bar(a,status);table(b,data.projects.map(p=>({...p.manifest,...p.kpi,...p.backlog_source})),[["id","Workspace"],["declared_verified","Declared verified"],["leaf_tasks","Total"],["blocked_dependencies","Dependency blockers"],["freshness","Evidence basis"]]);append(pair,a,b);$("panels").append(pair);
  gridtable("Milestone readiness",gatesDesc,list("milestones"),gates);
  gridtable("Release roadmap",gatesDesc,list("releases"),gates);
 }else if(view==="delivery"){
  const visible=new Set(filtered(all).map(x=>x.workspace+"/"+x.id));
  gridtable("David · next actions","Review order only. Equal priorities rotate across workspaces. Held stories have no position.",
    (data.review_queue||[]).filter(x=>visible.has(x.workspace+"/"+x.id)),[["position","Order"],["workspace","Workspace"],["id","Story"],["priority","Priority"],["queue","Action"],["owner","Next owner"],["reason","Reason"],["pending","Waiting on"]]);
  gridtable("David · readiness review",missing?"One or more backlogs unavailable.":"Declared links and holds. Confirm with registered admission before dispatch.",
    list("handoffs").filter(x=>visible.has(x.workspace+"/"+x.id)),[["id","Story"],["workspace","Workspace"],["status","Lifecycle"],["reviewers","Reviewers"],["reasons","Checks"]]);
  gridtable("Release roadmap",gatesDesc,filtered(list("releases")),gates);gridtable("Milestones & exit gates",gatesDesc,filtered(list("milestones")),gates);gridtable("Epic explorer","Backlog references resolved against canonical leaves.",filtered(list("epics")),gates);gridtable("Unified backlog","Filter, sort, and open an ID to inspect source references.",filtered(all),backlogCols);
 }else if(view==="requirements"){
  gridtable("Requirements readiness","Linked tasks are references, not proof of satisfaction.",filtered(req),[...common,["design_status","Design status"],["linked_tasks","Linked tasks"]]);gridtable("Canonical traceability","Requirement → task → criterion → test → milestone.",filtered(list("traceability")),[...common,["requirement_ref","Requirement"],["backlog_ref","Task"],["acceptance_criteria_ref","Criterion"],["test_ref","Test"],["milestone_ref","Milestone"]]);gridtable("Architecture components","Declared architecture catalogue.",list("components"),[["id","ID"],["name","Name"],["title","Title"],["status","Status"]]);gridtable("Architecture interfaces","Declared interface catalogue.",list("interfaces"),[["id","ID"],["name","Name"],["title","Title"],["status","Status"]]);gridtable("Bidirectional traceability & dependency topology","Declared requirements and test references; missing/unverified dependencies are surfaced.",filtered(all),[...common,["requirement_refs","Requirements"],["required_tests","Tests"],["unverified_dependencies","Dependency blockers"]]);
 }else if(view==="capabilities"){
  if(!data.agents){add("Capability visibility","Platform registry is displayed on the central observatory.");return}
  metrics([["Agent manifests",data.agents.length,"Registered, not operationally authorised"],["Skills declared active",data.skills.filter(s=>s.status==="active").length,"Manifest status only"],["Tools declared active",data.tools.filter(s=>s.status==="active").length,"Not runtime permission"]]);
  gridtable("Agent readiness","Registry declarations, operational authorisation and acceptance are distinct.",data.agents,[["id","ID"],["name","Agent"],["manifest_status","Manifest status"],["runtime_authorisation","Runtime authority"],["operational_acceptance","Operational acceptance"],["active_skills","Declared active skills"]]);gridtable("Skill catalogue","Declared manifest status.",data.skills,[["id","Skill"],["status","Status"]]);gridtable("Tool capabilities & permission vocabulary","Declarations do not imply installed runtime grants.",data.tools,[["id","Tool"],["status","Status"],["required_permissions","Required permission"]]);const design=add("Sarratum design reference","The normative v1.0 document and illustrative tokens are versioned under templates/design/sarratum. Operational role reconciliation remains pending.");const specimen=make("details"),summary=make("summary","Optional typography specimen");specimen.append(summary,make("p","Regal Z · 012, 34.","sarratum-calligraphic"),make("p","Manus · 012, 34.","manus-specimen"),make("p","Evaluation fonts; independently review hollow punctuation, the slashed zero and shaping at actual size.","sub"));design.append(specimen);
 }else if(view==="quality"){
  gridtable("Quality gates","Canonical declared gate status; not an independent new verdict.",list("quality_gates"),[...common,["backlog_refs","Backlog"],["acceptance_criteria_refs","Criteria"]]);const runs=list("test_runs");const p=add("Retained regression history","Historical native Noah results; source freshness is not inferred from an XML digest.");
  bar(p,Object.fromEntries(runs.map((r,i)=>[(r.finished_at||r.record)+" #"+(i+1),r.result.passed_count??null])));gridtable("Test evidence","JUnit digest checked against retained neighbour file; current source still requires native verification.",runs,[["record","Evidence"],["finished_at","Finished"],["result","Result"],["junit_digest_matches","Digest match"],["freshness","Freshness"]]);gridtable("Evidence references","Canonical verified status is distinct from fresh evidence.",all.filter(r=>r.evidence_ref||r.implementation_evidence_ref),[...common,["required_tests","Required tests"],["evidence_status","Evidence status"]]);
 }else if(view==="operations"){
  gridtable("Native session checkpoints","Last persisted checkpoints; no remote claim freshness implied.",data.sessions||[],[["session_id","Session"],["status","Status"],["active_task_id","Task"],["phase","Phase"],["claim","Claim receipt"],["reason_code","Reason"],["updated_at","Updated"]]);
  gridtable("Recent execution and workflow events","Sanitised central event metadata; private payloads stay in the authoritative store.",data.events||[],[["sequence","Sequence"],["timestamp","Time"],["event_type","Event"],["project_id","Workspace"]]);gridtable("Git & work readiness","Local tracked worktree observations; no remote mutations or claims.",data.projects.map(p=>({id:p.manifest.id,...p.git})),[["id","Workspace"],["status","Status"],["branch","Branch"],["head","HEAD"],["tracked_changes","Changes"],["conflicts","Conflicts"],["verification","Verification"]]);const p=add("Platform & environment","Native execution availability, not UAT certification.");p.append(make("pre",fmt(data.platform||"Central view only")));if(data.knowledge){const k=add("Knowledge & learning","Local inventory counts; Chroma health is not inferred.");bar(k,Object.fromEntries(Object.entries(data.knowledge).filter(([_,v])=>typeof v==="number")));k.append(make("p",data.knowledge.vector_status,"sub"))}gridtable("Current and pending tasks","Canonical priority and dependency state.",all.filter(i=>i.status!=="verified"),backlogCols);
 }else if(view==="usage"){
  const p=add("AI usage & cost","All Rig Operations (independent of workspace filter), last 31 UTC days; unavailable is not zero. Provider-reported usage only. Local estimates excluded; metered amount is not independently billed/invoice verified.");
  if(!usage){p.append(make("p","Usage source unavailable.","empty"));return}p.append(make("p","Source status: "+usage.usage_status+" · "+usage.from_utc+" – "+usage.through_utc,"sub"));
  const overall=usage.overall||{};const m=overall.metrics||{};metrics([["AI attempts",usage.usage_status==="available"?overall.attempts:"—","Deduplicated invocation records"],["Input tokens",m.input_tokens?.known_total??"—","Unknown attempts: "+(usage.usage_status==="available"?(m.input_tokens?.unknown_attempts??"—"):"—")],["Output tokens",m.output_tokens?.known_total??"—","Unknown attempts: "+(usage.usage_status==="available"?(m.output_tokens?.unknown_attempts??"—"):"—")],["Recorded metered cost",Object.entries(overall.cost_by_currency||{}).map(([k,v])=>k+" "+v.known_amount).join(" · ")||"—","Unknown cost attempts: "+(usage.usage_status==="available"?(overall.unknown_cost_attempts??"—"):"—")+" · not invoice verified"]]);const daily=(usage.daily||[]).flatMap(d=>Object.entries(d.agents).map(([agent,v])=>({id:d.day_utc+" / "+agent,day:d.day_utc,agent,attempts:v.attempts,input:v.metrics.input_tokens.known_total,output:v.metrics.output_tokens.known_total,unknown:v.metrics.input_tokens.unknown_attempts,cost:Object.entries(v.cost_by_currency||{}).map(([k,c])=>k+" "+c.known_amount).join(" · ")})));bar(p,Object.fromEntries((usage.daily||[]).map(d=>[d.day_utc,d.overall.attempts])));gridtable("Daily usage by agent","Known tokens, unknown attempts and costs in original currencies.",daily,[["day","UTC day"],["agent","Agent"],["attempts","Attempts"],["input","Input"],["output","Output"],["unknown","Unknown input"],["cost","Recorded metered cost"]]);const e=add("Execution efficiency","Actual execution state counts, no fabricated savings.");if(usage.execution_status==="available")bar(e,usage.execution_counts||{});else e.append(make("p","Execution counts unavailable.","empty"));
 }else if(view==="governance"){
  if(data.mode==="central"&&!workspace){
   if(data.localReleases===null)$("panels").append(make("p","Local release inventory unavailable.","empty"));
   else gridtable("Local Mac releases","Installed definitions. Process health is checked separately.",data.localReleases||[],[["id","Project"],["generation","Generation"],["revision","Revision"],["state","State"]]);
  }
  gridtable("Release readiness",gatesDesc,filtered(list("releases")),gates);if(data.mode==="central")gridtable("Human approval records","Immutable records, not proof of active grants or a quality verdict.",data.approvals||[],[["id","Reference"],["approval_kind","Kind"],["principal","Principal"],["action","Action"],["status","Status"],["expires_at","Expiry"]]);gridtable("Defects & observations","Recorded product/environment observations.",filtered(list("observations")),[...common,["classification","Classification"],["backlog_ref","Backlog ref"]]);gridtable("Restoration obligations","Authoritative backlog restoration records.",filtered(list("restoration")),[...common,["backlog_refs","Restoration tasks"],["target_milestones","Target"]]);gridtable("Technical debt & pending controls","Canonical task records, not an alternate debt register.",filtered(all.filter(r=>["technical_debt","control_restoration","defect","security_remediation"].includes(r.classification)||/debt|restor|exemption|defect|control/i.test(r.title||""))),backlogCols);
 }else if(view==="analytics"){
  if(data.mode==="central"){
   gridtable("Project runs","Verified local integration receipts. A second round indicates rework. Production promotion is separate.",data.package_history||[],[["workspace","Project"],["components","Components"],["round","Round"],["commit","Integration commit"],["suite","Test suite digest"],["id","Session"]]);
   const ci=data.ci_observations;
   const rows=(ci?.runs||[]).map(r=>({...r,workers:r.performance?.workers??null,wall_seconds:r.performance?.wall_seconds??null,min_available_memory:r.performance?.minimum_observed_available_memory_bytes??null,peak_load:r.performance?.peak_observed_load_1m??null}));
   gridtable("Retained CI performance","Local artifact observations, not live GitHub status. Full wall time only where measured; inherited timing is historical. Source: "+(ci?.status||"unavailable"),rows,[["id","Run / lane"],["mode","Evidence mode"],["count","Tests"],["workers","Workers"],["wall_seconds","Wall seconds"],["min_available_memory","Min available bytes"],["peak_load","Peak 1m load"],["recorded_at","Recorded"]]);
   gridtable("Slowest recorded tests","JUnit durations are measured case time, not wall time or CPU usage.",rows.flatMap(r=>(r.slow_tests||[]).map((t,i)=>({id:r.id+" / "+(i+1),run:r.id,...t}))),[["id","Record"],["test","Test"],["seconds","Seconds"]]);
   const c=data.commissioning;
   gridtable("Agent commissioning","Canonical external publication and verification status; current runtime grants are not evaluated.",c?.roles||[],[["id","Role"],["name","Agent"],["task","Backlog"],["manifest_status","Manifest"],["external_publication","External delivery"],["native_acceptance","Native acceptance"]]);
   gridtable("Outstanding commissioning obligations","Existing authoritative tasks; no competing register.",c?.obligations||[],[["id","Task"],["title","Title"],["status","Status"],["remaining","Remaining"]]);
  }
  metrics([["Linked requirements",missingRequirements?"Unavailable":req.filter(r=>r.linked_tasks?.length).length,"Declared traceability"],["Missing task links",missingRequirements?"Unavailable":req.filter(r=>!r.linked_tasks?.length).length,"Requirements without a leaf reference"],["Dependency blockers",missing?"Unavailable":all.filter(r=>r.unverified_dependencies.length).length,"Undelivered predecessors"]]);
  gridtable("Coordination intelligence","Latest 200 scoped coordination events per project. Unknown means there is no usable evidence.",data.projects.map(p=>({id:p.manifest.id,...p.coordination})),[["id","Project"],["status","Freshness"],["observed","Events"],["attention","Needs attention"],["source","Source"],["truncated","Limited history"]]);
  const bottlenecks=data.projects.flatMap(p=>(p.coordination?.bottlenecks||[]).map(s=>({...s,workspace:p.manifest.id})));
  if(bottlenecks.length)gridtable("Sources of delay","Khwarizmi ranks recurring waits and exceptions by event count within each project.",bottlenecks,[["workspace","Project"],["reason","Reason"],["count","Events"],["action","Next step"]]);
  const transitions=data.projects.flatMap(p=>(p.coordination?.history||[]).map(s=>({...s,workspace:p.manifest.id,observed:new Date(s.observed_at*1000).toLocaleString()})));
  if(transitions.length)gridtable("Coordination history","Choose an event number to inspect the checkpoint, permission decision and escalation.",transitions,[["record","Event"],["observed","Observed"],["workspace","Project"],["workflow","Workflow"],["task","Task"],["instance","Instance"],["reason","Reason"],["state","State"]]);
  if(list("cancelled").length)gridtable("Cancelled stories","Excluded from active work and delivery counts.",list("cancelled"));
  gridtable("Coordination signals","Uncertain outcomes and blocked work first. Use the workflow and task IDs for local history review.",data.projects.flatMap(p=>(p.coordination?.signals||[]).map(s=>({...s,record:String(s.sequence),workspace:p.manifest.id}))),[["workspace","Project"],["workflow","Workflow"],["task","Task"],["owner","Agent"],["state","State"],["reason","Reason"],["waits","Waits"],["attempts","Attempts"],["freshness","Freshness"],["action","Next step"],["record","Source event"]]);
  gridtable("Engineering measures","Per workspace. Ratios describe declared backlog data. Empty denominators stay unknown.",list("measures"),[["workspace","Project"],["id","Measure ID"],["definition","Measure"],["numerator","Count"],["denominator","Base"],["ratio","Ratio"],["status","Basis"],["source","Source"],["principle","Principle"]]);
  if(data.criterion_review){
   const review=data.criterion_review;
   gridtable("Commissioning by criterion",review.status==="unavailable"?"Review unavailable. Check backlog and criterion drift.":"Engineering coverage only. Use the story and ordinal in the coverage report for exact wording and test references.",filtered(review.rows),[["id","Story / criterion"],["status","Coverage"],["lifecycle","Story status"],["dependencies","Unverified dependencies"],["test_references","Test refs"]]);
  }
  gridtable("Risk-based verification & standards","Declared test coverage and blocked dependencies, not certified compliance.",all,[...common,["required_tests","Required tests"],["unverified_dependencies","Dependency blockers"]]);
  const gaps=[["Critical path & float","Duration and schedule baseline required"],["Schedule variance","Approved time baseline required"],["Historical forecasts","Comparable completion history required"],["Resource capacity","Time-based allocation required"],["Probabilistic forecasts","Sufficient calibrated history required"],["What-if simulator","Approved schedule and capacity inputs required"],["Five DORA metrics","Deployment, incident and recovery records required"],["SLO & error budgets","Service telemetry and SLO targets required"],["Runtime topology","Observed runtime dependencies required"],["Product quality","Product quality measurements required"],["Risk verification","Risk-to-test evidence required"],["Requirements readiness","Available in requirements view; criterion-level readiness pending"],["Bidirectional traceability","Available in requirements view; criterion-level evidence pending"],["Requirements volatility","Historical baselines required"],["Progressive release","Promotion and rollout telemetry required"],["Standards assurance","Independent compliance evidence required"],["Benefits realisation","Approved baselines and measured outcomes required"],["Engineering maturity","Approved model and assessment evidence required"],["Knowledge & vector health","Independent live health verification required"]];
  gridtable("Analytics measurement readiness","Unavailable metrics are not zero, simulated or inferred.",gaps.map(([title,reason],i)=>({id:"SDLC-"+(i+1),title,status:"not measured / partial",reason})),[["id","View"],["title","Metric"],["status","Status"],["reason","Missing source"]]);
 }else if(["control","conversation"].includes(view)){controller()}
}
function showActivation(element,data){
 const review=data.review, key={workspace:review.workspace,session:review.session_id};
 const title=make("h4","Awaiting activation · "+review.workspace);
 const hint=make("p","Integration "+review.integration.commit+" · "+(review.advance?"Update application main":"Leave application main unchanged")+
    (review.login_port?" · Install login service on "+review.login_port:" · No login service"));
 const details=make("details");append(details,make("summary","Tests, approvals and proposed lesson"),make("pre",JSON.stringify(review,null,2)));
 const cancel=make("button","Revoke pending activation");
 const run=make("button","Approve activation once"),notice=make("p","No activation has been requested.");
 run.onclick=async()=>{
  cancel.disabled=run.disabled=true;notice.textContent="Rechecking receipts, source and permissions…";
  try{
   const result=await ownerRequest("local-promote",{...key,promotion:data.promotion});
   notice.textContent=result.status+" · "+key.workspace+" · "+result.release.revision;
   queue();
  }catch(error){notice.textContent=error.message+" · Check the journal and release before taking any further action."}
 };
 cancel.onclick=async()=>{
  cancel.disabled=run.disabled=true;
  try{
   await ownerRequest("local-revoke",{...key,promotion:data.promotion});
   notice.textContent="Activation revoked. The integration remains available for inspection.";
  }catch(error){notice.textContent=error.message+" · Check the journal."}
 };
 element.replaceChildren(title,hint,details,run,cancel,notice);
}

function localDelivery(container){
 const section=make("section",undefined,"controls");
 const field=(label,id,tag="input")=>{
  const e=make(tag),l=make("label",label);
  e.id="local-"+id;l.htmlFor=e.id;e.autocomplete="off";append(section,l,e);
  return e;
 };
 section.append(make("h3","Local app delivery"),make("p","Use a clean project on this Mac. Preview checks the current branches. Applying runs one local goal. Updating app main is optional."));
 const project=field("Project ID","workspace");
 const op=field("Operation","operation","select");
 for(const [key,label] of [["build","Build and activate"],["create","Create, build and activate"],["ship","Integrate definitions and activate"],["combine","Integrate code for testing only"],["rollback","Restore previous release"],["login","Install at Mac login"]]){
  const option=make("option",label);option.value=key;op.append(option);
 }
 const idea=field("App description · leave blank for the committed brief","idea","textarea");
 idea.placeholder="Build a Workshop app. Track Name as text, Quantity as integer and Rate as money. Calculate Total as Quantity times Rate.";
 section.append(make("p","For a booking trial use a fresh project and this description. Build an Equipment Desk app. Schedule equipment reservations. Use midnight. Print a Booking slip. Review activation separately after integration."));
 const branches=field("Thread branches · comma separated","branches");
 const port=field("Optional port · installs a persistent login service","port");
 port.type="number";port.min=1024;port.max=65535;
 const advance=field("Fast-forward application main after activation","advance");advance.type="checkbox";
 const buttons=make("div",undefined,"actions"),output=make("pre","Preview a goal or check the active release.");
 output.setAttribute("role","status");output.setAttribute("aria-live","polite");
 const status=make("button","Check release"),preview=make("button","Preview goal"),apply=make("button","Approve and run once");
 append(buttons,status,preview,apply);append(section,buttons,output);container.append(section);
 const release=make("div"),resume=make("button","Review pending activation");
 section.append(resume,release);
 resume.onclick=async()=>{
  const workspace=project.value.trim();
  release.replaceChildren();resume.disabled=true;
  try{
   const journal=await ownerRequest("local-journal",{workspace});
   const available=journal.runs.filter(run=>run.awaiting_activation);
   if(!available.length)throw Error("No pending activation in the last five runs.");
   for(const row of available){
    const entry=make("div");release.append(entry);
    try{showActivation(entry,await ownerRequest("local-review",{workspace,session:row.session}))}
    catch(e){entry.textContent=row.session+" · "+e.message}
   }
  }catch(e){release.textContent=e.message}
  finally{resume.disabled=false}
 };
 let ticket=null,pending=false;
 function reset(){
  ticket=null;apply.disabled=true;
  branches.disabled=!["ship","combine"].includes(op.value);
  idea.disabled=!["build","create"].includes(op.value);
  advance.disabled=!["build","ship","create"].includes(op.value);
  port.disabled=!["build","create","ship","login"].includes(op.value);
  output.textContent="Preview the current selection before applying.";
 }
 section.oninput=()=>{release.replaceChildren();reset()};op.onchange=reset;reset();
 const inputs=[op,project,idea,branches,port,advance];
 async function submit(action){
  if(pending)return;
  if(!token){output.textContent="Enter the owner token first.";return}
  const body={workspace:project.value.trim()};
  if(action!=="status")Object.assign(body,{operation:op.value,idea:idea.disabled?null:idea.value.trim()||null,
    port:port.disabled||!port.value?null:Number(port.value),
    branches:branches.disabled?[]:branches.value.split(",").map(v=>v.trim()).filter(Boolean)});
  if(action!=="status"&&!advance.disabled&&advance.checked)body.advance=true;
  if(action==="apply"){
   if(!ticket)return;
   body.ticket=ticket;
  }
  pending=true;ticket=null;
  for(const e of [...inputs,status,preview,apply])e.disabled=true;
  output.textContent=action==="apply"?"Executing the reviewed goal…":"Checking release inputs…";
  try{
   const result=await ownerRequest(action==="apply"?"local-stream":"local-"+action,body,
      action==="apply"?({agent,label})=>{output.textContent=agent+" · "+label}:undefined);
   if(action==="preview"){
    ticket=result.ticket;
    apply.textContent=result.handoff?"Approve build and pause before activation":"Approve and run once";
   }
   if(result.status==="activation_review_required")showActivation(release,result);
   output.textContent=JSON.stringify(result,null,2);
   if(action==="apply")queue();
  }catch(err){output.textContent=err.message+" · Check release status before retrying."}
  finally{
   pending=false;
   for(const e of [...inputs,status,preview])e.disabled=false;
   const text=output.textContent,review=ticket;
   reset();output.textContent=text;ticket=review;apply.disabled=!ticket;
  }
 }
 status.onclick=()=>submit("status");preview.onclick=()=>submit("preview");apply.onclick=()=>submit("apply");
}
// Owner streams use authenticated POST. Credentials never enter EventSource URLs.
async function ownerRequest(action,body,progress){
 if(!token)throw Error("Enter your owner token first.");
 const r=await fetch("/api/control/"+action,{method:"POST",cache:"no-store",
  headers:{"Content-Type":"application/json","Authorization":"Bearer "+token},body:JSON.stringify(body)});
 if(!r.ok)throw Error((await r.json()).detail||"Request declined");
 if(!progress)return r.json();
 const reader=r.body.getReader(),decoder=new TextDecoder();
 let buffer="";
 for(;;){
  const {value,done}=await reader.read();
  if(done)throw Error("Stream interrupted. Check history before retrying.");
  buffer+=decoder.decode(value,{stream:true});
  let end;
  while((end=buffer.indexOf("\n\n"))>=0){
   const lines=buffer.slice(0,end).split("\n");buffer=buffer.slice(end+2);
   if(lines[0].startsWith(":"))continue;
   const payload=JSON.parse(lines[1].slice(6));
   if(lines[0]==="event: result")return payload;
   if(lines[0]==="event: blocked")throw Error(payload.detail);
   progress(payload);
  }
 }
}

function chatText(parent,text){
 // Small text-only Markdown subset. Never interpret provider HTML or link targets.
 const lines=text.split("\n");
 function rich(tag,line){
  const el=make(tag);
  for(const chunk of line.split(/(\*\*[^*]+\*\*|`[^`]+`)/g)){
   if(chunk.startsWith("**")&&chunk.endsWith("**")&&chunk.length>4)el.append(make("strong",chunk.slice(2,-2)));
   else if(chunk.startsWith("`")&&chunk.endsWith("`")&&chunk.length>2)el.append(make("code",chunk.slice(1,-1)));
   else el.append(chunk);
  }
  return el;
 }
 const cells=line=>line.trim().replace(/^\||\|$/g,"").split("|").map(s=>s.trim());
 for(let i=0;i<lines.length;i++){
  const line=lines[i];
  if(line.startsWith("```")){
   const code=[];while(++i<lines.length&&!lines[i].startsWith("```"))code.push(lines[i]);
   const copy=make("button","Copy code"),raw=code.join("\n");
   copy.onclick=async()=>{try{await navigator.clipboard.writeText(raw);copy.textContent="Copied"}catch{copy.textContent="Select code to copy"}};
   append(parent,copy,make("pre",raw));
  }else if(line.includes("|")&&lines[i+1]?.includes("|")&&cells(lines[i+1]).every(v=>/^:?-{3,}:?$/.test(v))){
   const wrap=make("div",undefined,"chat-table"),table=make("table");
   const row=(line,tag)=>{const tr=make("tr");for(const c of cells(line))tr.append(rich(tag,c));table.append(tr)};
   row(line,"th");i++;while(lines[i+1]?.includes("|"))row(lines[++i],"td");
   wrap.append(table);parent.append(wrap);
  }else if(/^#{1,4} /.test(line))parent.append(rich("h4",line.replace(/^#+ /,"")));
  else if(line.trim())parent.append(rich("p",line.replace(/^[-*] /,"• ")));
 }
}

let lastRoom=null;
function adamConversation(container){
 const el=(tag,cls,text)=>make(tag,text,cls),button=(title,fn)=>{const b=make("button",title);b.onclick=fn;return b};
 const box=el("section","studio"),rail=el("aside","chat-rail"),center=el("section","chat-center"),
 context=el("aside","chat-context"),log=el("div","chat-log"),foot=el("div","chat-compose"),
 info=el("div","chat-note"),title=make("h3","Talk to Adam"),quota=make("small","Local owner console"),
 state=el("div","chat-state"),jump=button("Latest ↓",()=>bottom()),threads=el("div","chat-threads"),
 summary=make("p","Your latest conversation summary will appear here."),refs=make("div"),
 runs=el("div","chat-runs"),actions=el("div","chat-actions"),timeline=make("ol"),route=make("select");
 let active=null,ticket=null,busy=false,rows=[],pending=null,unread=false;
 function field(id,placeholder,tag="input"){
  const e=make(tag);e.id="chat-"+id;e.autocomplete="off";e.placeholder=placeholder;e.setAttribute("aria-label",placeholder);return e
 }
 const wid=field("workspace","Workspace ID"),topic=field("thread","Conversation name"),
 search=field("search","Search recent messages"),message=field("message","Message Adam, start with @Mary or use /intent for local matching","textarea"),
 port=field("port","Optional login port"),newProject=field("createProject","Create independent project"),advance=field("advance","Update application main"),repair=field("repair","Allow one draft correction");
 const calls=field("calls","Maximum calls"),hours=field("hours","Hours"),assist=field("assist","Diagnose stopped delivery");
 const sol=field("sol","Include Aharon on Sol"),solInfo=make("small");
 assist.type=sol.type="checkbox";sol.checked=false;
 sol.onchange=()=>{ticket=null;info.textContent="Review chat access to confirm this choice.";refresh()};
 for(const [input,max] of [[calls,12],[hours,48]]){
  input.type="number";input.min=1;input.max=max;input.value=max;input.oninput=()=>{ticket=null;refresh()};
 }
 const menu=make("datalist");menu.id="room-suggestions";wid.setAttribute("list",menu.id);
 for(const id of new Set(["rig-build",...data.projects.map(p=>p.manifest.id).filter(Boolean)])){const o=make("option");o.value=id;menu.append(o)}
 wid.value=lastRoom?.workspace||workspace||"";topic.value=lastRoom?.thread||"main";topic.maxLength=40;
 message.rows=2;message.maxLength=3000;newProject.type=advance.type=repair.type="checkbox";port.type="number";port.min=1024;port.max=65535;
 const people=["Adam","Mary","Aharon","David","Idris","Noah","Solomon","Moshe","Khwarizmi","Sarratum"];
 route.setAttribute("aria-label","Address a specialist");
 for(const who of people){const o=make("option","@"+who+(who==="Aharon"?" · Sol required":""));o.value=who;route.append(o)}
 const room=()=>({workspace:wid.value.trim(),thread:topic.value.trim()||"main"});
 const post=(name,extra={},progress)=>ownerRequest("chat-"+name,{...room(),...extra},progress);
 const progress=({agent,label})=>{
  state.textContent=agent+" · "+label;timeline.append(make("li",agent+" · "+label));
  while(timeline.children.length>7)timeline.firstChild.remove();
 };
 const bottom=()=>{log.scrollTop=log.scrollHeight;unread=false;jump.hidden=true};
 log.setAttribute("role","log");log.setAttribute("aria-label","Conversation history");log.tabIndex=0;
 log.onscroll=()=>{if(log.scrollHeight-log.scrollTop-log.clientHeight<60){unread=false;jump.hidden=true}else jump.hidden=false};
 jump.hidden=true;jump.className="jump";state.setAttribute("role","status");info.setAttribute("aria-live","polite");
 function resize(){message.style.height="auto";message.style.height=Math.min(150,message.scrollHeight+4)+"px"}
 function addMessage(name,text,time,mine=false){
  const row=el("article",mine?"mine":"reply"),badge=el("span","chat-face",mine?"Y":name[0]),
  content=el("div","chat-content"),header=make("header");
  append(header,make("strong",name),make("small",time?new Date(time).toLocaleString():"Sending…"));
  content.append(header);chatText(content,text);append(row,badge,content);log.append(row);return content;
 }
 function display(row){
  addMessage(row.correction?"Draft correction":row.remember?"You · saved":"You",row.message,row.date,true);
  const content=addMessage(row.speaker||"Adam",row.reply,row.date);
  content.append(make("small","Retrieval · "+row.retrieval+"   /   Suggested · "+row.consult));
  if(row.citations.length)content.append(make("p","Sources · "+row.citations.join(", ")));
  if(row.brief_issue)content.append(make("p","Brief needs revision · "+row.brief_issue.replaceAll("_"," "),"issue"));
  const controls=el("div","chat-actions");
  const ask=button("Ask "+row.consult,()=>{route.value=row.consult;route.onchange()});
  controls.append(ask);
  if(row.brief){
   const draft=make("details");append(draft,make("summary","Application brief"),make("p",row.brief));content.append(draft);
   controls.append(button("Preview with David",task(async()=>{
    const local={workspace:room().workspace,operation:newProject.checked?"create":"build",advance:advance.checked,idea:row.brief,branches:[],port:port.value?Number(port.value):null};
    pending=null;decision.replaceChildren();progress({agent:"David",label:"Validating the saved brief"});
    const plan=await ownerRequest("local-preview",local);
    const app=plan.proposal.app;
    const details=make("details");append(details,make("summary","Exact plan and changes"),make("pre",JSON.stringify(plan,null,2)));
    append(decision,make("h4","Review · "+app.title),make("p",(local.operation==="create"?"Create project and commit its initial scaffold · ":"")+local.workspace+" · "+(local.port?"Activate and install login service on "+local.port:"Activate local database only")),
      make("p",row.brief),make("p",plan.handoff?"First run builds and checks the integration. A separate approval activates it.":local.advance?"Activates, then fast-forwards this application’s main branch. No push or model calls.":"Creates a tested integration branch. No update to project main. No model calls."),details,
      button(plan.handoff?"Approve build and pause before activation":"Approve this build and activate",task(async()=>{
       if(!pending)throw Error("Preview this goal again");
       const exact=pending;pending=null;decision.replaceChildren();
       let result;
       const diagnose=assist.checked;assist.checked=false;
       try{result=await ownerRequest("local-stream",exact,progress)}
       catch(error){
        await journal().catch(()=>{});
        if(!diagnose||!box.isConnected||!active||active.paused||active.next_turn>active.max_invocations)throw error;
        const draft=await ownerRequest("local-diagnose",{workspace:room().workspace,session:exact.ticket.session_id});
        const chat=active;chat.paused=true;
        const advice=await post("stream",{session_id:chat.session_id,turn:chat.next_turn,message:draft.draft},progress);
        rows.push(advice.entry);chat.next_turn++;chat.paused=false;draw();bottom();
        info.textContent="Delivery stopped. Diagnostic advice only. Check the delivery receipts before acting.";return
       }
       if(result.status==="activation_review_required"){
        showActivation(decision,result);await journal();queue();return;
       }
       decision.append(make("h4","Moshe · "+result.status),make("p",result.integration?.ref||result.session_id));
       if(exact.operation==="create")decision.append(make("p","Project created. Revoke and reopen chat to refresh its project sources."));
       await journal();queue();
      })),button("Dismiss",()=>{pending=null;decision.replaceChildren()}));
    pending={...local,ticket:plan.ticket};decision.scrollIntoView({block:"nearest"});
   })));
   controls.append(button("Use in local build preview",()=>{
    const target=$("local-workspace"),op=$("local-operation"),idea=$("local-idea");
    op.value="build";op.dispatchEvent(new Event("change"));target.value=room().workspace;idea.value=row.brief;
    idea.dispatchEvent(new Event("input",{bubbles:true}));idea.focus()
   }));
  }
  content.append(controls);
 }
 function draw(){
  log.replaceChildren();const q=search.value.toLowerCase();
  for(const row of rows)if([row.message,row.reply,row.speaker,row.brief,...row.citations].join(" ").toLowerCase().includes(q))display(row);
  if(!log.children.length)log.append(make("p",q?"No matches in the latest 200 turns.":"Your conversation starts here. Choose a workspace and review chat access.","chat-empty"));
  const recent=rows.at(-1);summary.textContent=recent?.summary||"Decisions and open questions will appear here.";
  refs.replaceChildren(...(recent?.citations||[]).map(r=>make("p",r)));bottom();
 }
 function refresh(){
  const locked=busy||!active||active.paused||active.next_turn>(active.max_invocations??12);
  for(const e of [load,review,wid,topic,create,search,port,newProject,advance,calls,hours,assist,sol,...threads.querySelectorAll("button"),...decision.querySelectorAll("button")])e.disabled=busy;
  stop.disabled=!active;open.disabled=busy||!ticket;
  solInfo.textContent=active?.sol_status==="authorised"?"Aharon · Sol (gpt-6.2-sol) approved for this chat":
   active?.sol_status==="renew"?"Aharon · access changed. Revoke and review again.":"Aharon needs separate Sol approval.";
  route.querySelector('[value="Aharon"]').disabled=active?.sol_status!=="authorised";
  for(const e of [message,send,repair,route,...log.querySelectorAll("button")])e.disabled=locked;
  weekly.disabled=busy||!active;
  title.textContent=room().workspace?room().workspace+" / "+room().thread:"Talk to Adam";
  quota.textContent=!active?"No active chat":active.paused?"Paused · check history before retrying":
   ((active.max_invocations??12)+1-active.next_turn)+" turns left · expires "+new Date(active.expires_at).toLocaleString();
  state.classList.toggle("waiting",busy);if(!busy)state.textContent=active&&!locked?"Ready":"Waiting for access";
 }
 function task(fn,authorising=false){
  return async()=>{
   if(busy)return;if(!authorising)ticket=null;busy=true;info.textContent="";timeline.replaceChildren();refresh();state.textContent="Working…";
   try{await fn()}catch(err){
    const reason=String(err.message);
    if(active?.paused){draw();info.textContent="Check history before retrying."}
    const hints={sol_route_unavailable:"Aharon unavailable. Verify the private Sol inventory or uncheck Sol and review Luna only.",
     chat_route_unavailable:"This agent requires a different model profile. Try @Adam for intake advice.",
     workspace_or_plan_missing:"Select Create new project for a new workspace, or use a committed application.",
     integrate_previous_release_first:"Integrate the last approved branch into project main before a new release.",
     new_workspace_required:"Choose a new project ID or uncheck Create new project for an existing workspace.",
     chat_source_changed:"Workspace or controller changed. Revoke and review chat access again.",
     sources_changed_review_again:"Workspace sources changed. Revoke and review access again."};
    info.textContent=hints[reason]||reason.replaceAll("_"," ")+". Check conversation or release history before retrying.";
   }finally{busy=false;refresh()}
  }
 }
 function reset(){
  pending=null;ticket=null;active=null;rows=[];search.value=message.value="";decision.replaceChildren();runs.replaceChildren();timeline.replaceChildren();
  threads.replaceChildren();info.textContent="";route.value="Adam";sol.checked=assist.checked=newProject.checked=advance.checked=repair.checked=false;port.value="";draw();refresh()
 }
 async function journal(){
  if(room().workspace==="rig-build"){
   runs.replaceChildren();
   const sid=make("input");sid.placeholder="Interrupted Rig session ID";sid.maxLength=96;
   const prepare=button("Prepare agent diagnosis",task(async()=>{
    const key=JSON.stringify(room());
    const answer=await ownerRequest("native-diagnose",{session_id:sid.value.trim()});
    if(key!==JSON.stringify(room())||!box.isConnected)return;
    if(message.value.trim())throw Error("Save your draft first");
    message.value=answer.draft;resize();message.focus();
    info.textContent="Review before sending to "+answer.agent+". This will use one turn. No action will be retried.";
   }));
   append(runs,sid,prepare);return
  }
  const key=JSON.stringify(room());
  const data=await ownerRequest("local-journal",{workspace:room().workspace});
  if(key!==JSON.stringify(room())||!box.isConnected)return;
  runs.replaceChildren();
  for(const run of data.runs){
   const entry=make("details");append(entry,make("summary",(run.complete?"Completed":run.revoked?"Revoked":run.awaiting_activation?"Awaiting activation":"Check state")+" · "+new Date(run.created*1000).toLocaleString()),make("small",run.session));
   for(const step of run.steps)entry.append(make("p",step.agent+" · "+step.label+(step.execution?" ✓":" · unconfirmed")));
   if(run.awaiting_activation)entry.append(button("Review pending activation",task(async()=>{
    const data=await ownerRequest("local-review",{workspace:room().workspace,session:run.session});
    if(key===JSON.stringify(room())&&box.isConnected)showActivation(decision,data);
   })));
   if(run.intervention){
    const item=run.intervention;
    entry.append(make("p",item.agent+" · "+item.code.replaceAll("_"," ")+" · "+item.advice));
    entry.append(button("Prepare diagnostic question",task(async()=>{
      const draft=await ownerRequest("local-diagnose",{workspace:room().workspace,session:run.session});
      if(key!==JSON.stringify(room())||!box.isConnected)return;
      if(message.value.trim())throw Error("Save your draft first");
      message.value=draft.draft;resize();message.focus();
      info.textContent="Review and send when ready. If out of turns, review a new chat allowance.";
    })));
   }
   runs.append(entry);
  }
 }
 async function resume(){
  if(!room().workspace)throw Error("Choose a workspace");
  const result=await post("history");rows=result.messages;
  active=result.sessions.find(s=>!s.paused&&s.next_turn<=s.max_invocations)||result.sessions[0]||null;ticket=null;lastRoom=room();draw();
  const list=await post("list");threads.replaceChildren();
  for(const row of list.threads){
   const b=button("# "+row.thread+" · "+row.count,task(async()=>{topic.value=row.thread;reset();await resume()}));
   b.setAttribute("aria-current",String(row.thread===room().thread));threads.append(b);
  }
  await journal().catch(()=>{runs.textContent="No delivery history available."});
 }
 const load=button("Load conversation",task(resume)),review=button("Review chat access",task(async()=>{
  ticket=null;await resume();
  if(active&&!active.paused&&active.next_turn<=(active.max_invocations??12)){info.textContent="You already have access. Revoke to renew.";return}
  if(!calls.checkValidity()||!hours.checkValidity()||!calls.value||!hours.value)throw Error("Choose 1–12 calls and 1–48 hours");
  const plan=await post("preview",{calls:Number(calls.value),hours:Number(hours.value),sol:sol.checked});ticket=plan.ticket;
  const b=plan.budget;
  info.textContent=plan.scope+" "+plan.workspace+" / "+room().thread+" · "+plan.max_invocations+
   " shared calls until "+new Date(ticket.expires_at).toLocaleString()+". Per call "+b.max_input_tokens+
   " input and "+b.max_output_tokens+" output tokens, "+b.timeout_seconds+" seconds. "+
   plan.sources+" records ("+plan.paths.join(", ")+"). No project writes. Keep secrets out of chat.";
 })),open=button("Authorise chat",task(async()=>{const reviewed=ticket;ticket=null;await post("open",{ticket:reviewed});sol.checked=false;await resume()},true)),
 create=button("+ New conversation",()=>{topic.value="";reset();topic.focus();info.textContent="Use a unique lowercase name with hyphens, then review chat access."}),
 stop=button("Revoke chat",async()=>{
  if(!active)return;
  const sid=active.session_id;
  try{await post("stop",{session_id:sid});if(active?.session_id===sid){active=null;ticket=null;info.textContent="Chat revoked. History retained.";refresh()}}
  catch{info.textContent="Check conversation status."}
 });
 const weekly=button("Review knowledge",task(async()=>{
  const r=await post("send",{session_id:active.session_id,turn:active.next_turn,message:"/review"});
  info.textContent="Reviewed "+r.report.reviewed+" records · Duplicate titles "+JSON.stringify(r.report.duplicate_titles)
 }));
 const send=button("Send",task(async()=>{
  const current=active,body=message.value.trim();if(!body)return;
  search.value="";draw();addMessage("You",body,null,true);bottom();current.paused=true;
  const result=await post("stream",{session_id:current.session_id,turn:current.next_turn,message:body,repair:repair.checked},progress);
  if(result.status==="answered"){
   const follow=log.scrollHeight-log.scrollTop-log.clientHeight<65,offset=log.scrollTop;
   rows.push(result.entry);if(result.correction)rows.push(result.correction);
   const link=threads.querySelector('[aria-current="true"]');
   if(link)link.textContent=link.textContent.replace(/\d+$/,n=>String(Number(n)+(result.correction?2:1)));
   repair.checked=false;
   current.next_turn=result.turn+1;current.paused=Boolean(result.correction_stopped);
   message.value="";route.value="Adam";resize();draw();
   if(!follow){log.scrollTop=offset;jump.hidden=false;unread=true}
   if(result.correction_stopped)info.textContent="Draft correction stopped. Load conversation before continuing.";
  }else{message.value="";current.paused=false;draw();info.textContent=JSON.stringify(result.report)}
  setTimeout(()=>{if(!unread)message.focus({preventScroll:true})},0)
 }));
 send.className="chat-send";send.setAttribute("aria-label","Send message");
 const decision=el("div","chat-decision"),opts=el("div","chat-actions"),check=make("label");
 append(check,repair,document.createTextNode(" One extra Idris turn for an invalid draft"));
 append(opts,route,send);append(foot,state,info,decision,message,opts,check,make("small","Enter sends · Shift + Enter adds a line · /remember saves a note"));
 const heading=el("div","chat-head");append(heading,el("span","chat-face","A"),append(make("div"),title,quota),jump);
 append(rail,make("h3","Conversations"),make("label","Workspace"),wid,menu,make("label","Conversation"),topic,create,load,threads,append(make("label"),document.createTextNode("Calls · up to 12"),calls),append(make("label"),document.createTextNode("Hours · up to 48"),hours),append(make("label"),sol,document.createTextNode(" Include Aharon on Sol")),solInfo,review,open,stop);
 append(center,heading,search,log,foot);
 append(context,make("h3","Working context"),summary,refs,weekly,make("h4","Activity"),timeline,make("h4","Local delivery"),append(make("label"),newProject,document.createTextNode(" Create new project")),port,append(make("label"),advance,document.createTextNode(" Fast-forward app main after activation")),append(make("label"),assist,document.createTextNode(" Use one chat turn to diagnose a stopped build")),runs,button("Refresh delivery",task(journal)));
 append(box,rail,center,context);container.append(box);
 wid.oninput=topic.oninput=reset;newProject.oninput=advance.oninput=port.oninput=()=>{pending=null;decision.replaceChildren()};
 search.oninput=()=>{draw();refresh()};
 route.onchange=()=>{message.value="@"+route.value+" "+message.value.replace(/^@[\w-]+[:,]?\s*/,"");message.focus();resize()};
 message.oninput=resize;message.onkeydown=e=>{if(e.key==="Enter"&&!e.shiftKey&&!e.isComposing){e.preventDefault();if(!e.repeat)send.click()}};
 draw();refresh();if(lastRoom&&token)load.click()
}
function controller(){
 const p=add("Owner access","Use the private token from your terminal. It stays in this tab’s memory.");
 if(!config||!config.enabled){
  p.append(make("p","Controls disabled. Run bash scripts/adam-console.sh in the Rig checkout to enable owner access.","alert"));
  const check=make("button","Check access");check.onclick=async()=>{await load();render()};p.append(check);return
 }
 const container=make("div",undefined,"controls");p.append(container);
 const field=(label,id,type="text")=>{const l=make("label",label);l.htmlFor=id;const i=make("input");i.id=id;i.type=type;i.autocomplete="off";append(container,l,i);return i};
 const password=field("Local owner token","owner-token","password");password.value=token;password.oninput=()=>{token=password.value};
 if((!living||view==="conversation")&&config.operations?.includes("chat-preview"))adamConversation(container);
 if(config.operations?.includes("local-preview"))localDelivery(container);
 if(view==="conversation")return;
 if(config.review_only)container.append(make("p","Planning session. This token cannot change a project, approve work, or invoke a model."));
 const label=make("label","Adam request · structured JSON");label.htmlFor="adam-request";const area=make("textarea");area.id="adam-request";area.placeholder='{"request_id":"demo-01","workspace_id":"demo","intent":"new_project"}';append(container,label,area);
 const digest=field("Reviewed request digest","request-digest");digest.value=requestDigest;const session=field("Session or batch ID","session-id"),goal=field("Exact reviewed native envelope digest","goal-digest"),out=make("pre","No control operation submitted.");
 if(config.review_only){
  for(const e of [label,area,digest,goal,container.querySelector('label[for="request-digest"]'),container.querySelector('label[for="goal-digest"]')])e?.remove();
 }
 const actions=make("div",undefined,"actions");out.setAttribute("role","status");out.setAttribute("aria-live","polite");container.append(actions,out);
 async function call(action,body){if(!token){out.textContent="Owner token required.";return}if(!["brief-plan","story-usage","native-progress","preview-request","status","package-status","package-lesson","batch-status","review-goal"].includes(action)&&!confirm("Authorise "+action+" through Rig's existing controls?"))return;out.textContent="Running "+action+"…";try{const r=await fetch("/api/control/"+action,{method:"POST",headers:{"Content-Type":"application/json","Authorization":"Bearer "+token},body:JSON.stringify(body)});const d=await r.json();out.textContent=JSON.stringify(d,null,2);if(action==="preview-request"&&d.digest){requestDigest=d.digest;digest.value=d.digest}if(action==="review-goal"&&d.digest)out.textContent+="\nReview the exact private file on disk before manually entering its digest.";if(!r.ok)return;if(action==="brief-plan"){
  const summary=[d.workspace_id+" · "+d.status,d.stories.length+" stories  /  "+d.waves.length+" waves"];
  d.waves.forEach((ids,n)=>summary.push("Wave "+(n+1)+"  "+ids.join(" + ")));
  for(const row of d.stories){
   summary.push("",row.id+"  "+row.title,"Depends on  "+(row.dependencies.join(", ")||"none"));
   for(const ac of row.acceptance_trace)summary.push("  "+ac.id+"  "+ac.criterion+"  ["+ac.mode+" · pending]");
  }
  out.textContent=summary.join("\n")+"\n\n"+JSON.stringify(d,null,2);
 }queue()}catch(e){out.textContent="Controller unavailable: "+e.message}}
 function button(label,action,body){const b=make("button",label);b.onclick=async()=>{b.disabled=true;try{await call(action,body())}catch(e){out.textContent="Invalid input: "+e.message}finally{b.disabled=false}};actions.append(b)}
 if(config.operations?.includes("brief-plan")){
  const story=field("Rig story for 31-day usage","usage-story");story.placeholder="RIG-0020.5";
  const brief=make("textarea");brief.id="delivery-brief";brief.placeholder="Paste a project brief JSON document";
  const explain=make("label","Project plan preview · see docs/project-brief-example.json");explain.htmlFor=brief.id;
  append(container,explain,brief);
  button("Plan project brief","brief-plan",()=>({brief_text:brief.value}));
  button("Show story usage","story-usage",()=>({story:story.value.trim()}));
  button("Check local Chroma","vector-health",()=>({}));
  button("Native progress","native-progress",()=>({session_id:session.value.trim()}));
  container.append(actions,out);
 }
 if(config.review_only)return;
 button("Preview Adam request","preview-request",()=>({request:JSON.parse(area.value)}));button("Submit reviewed request","submit-request",()=>({request:JSON.parse(area.value),digest:digest.value}));for(const [action,label] of [["status","Session status"],["package-status","Package status"],["package-lesson","Verified lesson"],["batch-status","Batch status"],["batch-resume","Resume approved batch"],["batch-revoke","Revoke batch"],["package-resume","Resume approved package"],["package-revoke","Revoke package"],["pause","Pause"],["cancel","Cancel"],["review-goal","Review native goal"]])button(label,action,()=>({session_id:session.value}));button("Approve reviewed goal","approve-goal",()=>({session_id:session.value,digest:goal.value}));button("Run / resume approved goal","run-goal",()=>({session_id:session.value,digest:goal.value}));
}
async function load(){
 if(busy){queued=true;return}busy=true;
 const requested=workspace;
 try{
  const r=await fetch("/api/intelligence"+(requested?"?workspace="+encodeURIComponent(requested):""),{cache:"no-store"});
  if(!r.ok)throw Error("Source unavailable");const fresh=await r.json();
  if(requested!==workspace){queued=true;return}
  if(requestedWorkspace&&fresh.mode==="central"&&fresh.workspaces.some(w=>w.id===requestedWorkspace)&&requestedWorkspace!==workspace){workspace=requestedWorkspace;requestedWorkspace="";queued=true;return}
  requestedWorkspace="";
  if(fresh.mode==="central"&&!requested){
   fresh.localReleases=await fetch("/api/local-releases",{cache:"no-store"}).then(r=>r.ok?r.json():null).catch(()=>null);
   if(requested!==workspace){queued=true;return}
  }
  data=fresh;lastRead=Date.now();
  const select=$("workspace"),opts=data.workspaces,old=Array.from(select.options).map(o=>[o.value,o.textContent]);
  const next=[...(data.mode==="central"?[["","All workspaces"]]:[]),...opts.map(w=>[w.id,w.name])];
  if(JSON.stringify(old)!==JSON.stringify(next)){select.replaceChildren(...next.map(([v,k])=>new Option(k,v)))}
  select.value=workspace||(data.mode==="workspace"?opts[0]?.id||"":"");select.disabled=data.mode==="workspace";
  $("mode").textContent=data.mode==="central"?"Rig Operations":"Workspace observatory";
  $("timestamp").textContent="Source read "+new Date(data.generated_at).toLocaleString();
  $("source-summary").textContent="Scope: "+(workspace|| (data.mode==="workspace"?opts[0]?.id||"Unavailable":"All discovered workspaces"))+" · canonical backlog / declared status · current snapshot, acceptance not revalidated";
  document.querySelectorAll("[data-central]").forEach(e=>e.hidden=data.mode!=="central"||!!workspace);
  if((data.mode!=="central"||workspace)&&["usage","control","conversation"].includes(view))navigate("overview",false);
  if(data.mode==="central"){if(view==="usage"&&!workspace)usage=await fetch("/api/observability").then(r=>r.ok?r.json():null).catch(()=>null);if(!workspace&&(!config?.enabled||view==="conversation"||view==="control"))config=await fetch("/api/control/config").then(r=>r.ok?r.json():null).catch(()=>null)}
  if(requested!==workspace){queued=true;return}
  $("notice").replaceChildren();const warnings=data.projects.flatMap(p=>p.warnings);if(warnings.length)$("notice").append(make("div",warnings.join(" · "),"alert"));
  const signature=JSON.stringify([view,workspace,data.projects,data.agents,data.skills,data.tools,data.sessions,data.events,data.approvals,data.platform,data.knowledge,data.ci_observations,data.commissioning,data.priority_audit,data.package_history,data.localReleases,usage,config]);
  if(living)await reconcile(signature);
  else if(signature!==currentSignature||!$("panels").children.length){
   if($("detail").open||$("panels").contains(document.activeElement)||view==="control"&&$("owner-token"))pendingRender=true;
   else{currentSignature=signature;render()}
  }
  if(deepRecord&&!$("detail").open){$("notice").append(make("div","Requested record not present in the current scope or view.","alert"));deepRecord=null;syncURL()}
  if(connectionState==="resync")connection("connected","Stream connected · snapshot reconciled");
  if(!deepRecord&&!$("detail").open)syncURL();
 }catch(e){if(requested===workspace){
 if(living){
  if(surface&&data&&!living.hidden)await reconcile("",true).catch(()=>{});
  else {living.hidden=false;living.textContent="Delivery source unavailable. ";const link=make("a","Open classic dashboard");link.href="/intelligence?classic=1";living.append(link);surface=null}
 }
 $("notice").replaceChildren(make("div","Unable to refresh: "+e.message+". Last displayed records may be stale.","alert"));$("timestamp").textContent=lastRead?"Stale snapshot · last read "+new Date(lastRead).toLocaleString():"Source unavailable"}}
 finally{busy=false;if(queued){queued=false;queue()}}
}
function queue(){clearTimeout(refreshTimer);refreshTimer=setTimeout(load,500)}
function navigate(target,reset=true){
 if(!views[target])return;view=target;
 for(const el of $("nav").querySelectorAll("button")){el.removeAttribute("aria-current");if(el.dataset.view===view)el.setAttribute("aria-current","page")}
 if(reset){$("query").value="";$("status-filter").value="";$("release-filter").value="";deepRecord=null}
 render();if(!deepRecord&&!$("detail").open)syncURL();if(view==="usage")load()
}
$("nav").addEventListener("click",e=>{const b=e.target.closest("button[data-view]");if(b&&!b.hidden)navigate(b.dataset.view)});
$("workspace").onchange=()=>{workspace=$("workspace").value;data=null;usage=null;lastRead=0;deepRecord=null;currentSignature="";$("panels").replaceChildren(make("p","Loading selected scope…","empty"));$("source-summary").textContent="Loading selected scope";$("timestamp").textContent="Waiting for source";syncURL();load()};
$("refresh").onclick=load;
for(const id of ["query","status-filter","release-filter"])$(id).addEventListener(id==="query"?"input":"change",render);
$("presentation").onchange=()=>{setPresentation($("presentation").value,$("theme").value);syncURL()};
$("theme").onchange=()=>{setPresentation($("presentation").value,$("theme").value);syncURL()};
$("panels").addEventListener("focusout",()=>setTimeout(()=>{if(pendingRender&&!$("panels").contains(document.activeElement)&&!$("detail").open&&!["control","conversation"].includes(view)){pendingRender=false;render()}},0));
function connect(){
 source=new EventSource("/api/events");source.onopen=()=>{connection("resync","Stream connected · reconciling");queue()};
 source.onerror=()=>connection("disconnected","Stream disconnected · snapshot fallback");
 for(const name of ["snapshot","resync"]){source.addEventListener(name,e=>{eventTime(e);connection("resync","Resynchronising snapshot");queue()})}
 for(const event of ["workspace.created","backlog.updated","requirements.updated","execution.started","execution.completed","execution.updated","ai.invocation.completed","workflow.updated"])source.addEventListener(event,e=>{eventTime(e);acceptedActivity(e);queue()})
}
setPresentation(initial.get("presentation"),initial.get("theme"));
const entry=initial.get("view");
view=Object.hasOwn(views,entry)?entry:({architecture:"requirements",agents:"capabilities",execution:"operations",risk:"governance",owner:"control"})[entry]||"overview";
for(const el of $("nav").querySelectorAll("button")){el.removeAttribute("aria-current");if(el.dataset.view===view)el.setAttribute("aria-current","page")}
load();connect();setInterval(()=>{staleLabel();if(!document.hidden)queue()},15000);

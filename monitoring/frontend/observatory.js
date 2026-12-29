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
if ($("still")) $("still").onchange=()=>{root.dataset.motion=$("still").checked?"still":"normal"};
function setPresentation(mode,theme){
 root.dataset.presentation=["inspector","operational"].includes(mode)?mode:"contemplative";
 root.dataset.mode=root.dataset.presentation;
 root.dataset.theme=theme==="luminous"?"luminous":"nocturnal";
 $("presentation").value=root.dataset.presentation;$("theme").value=root.dataset.theme;
}
function syncURL(record=null){
 const url=new URL(location.href);url.search="";
 for(const [k,v] of Object.entries({view,workspace,presentation:root.dataset.presentation,theme:root.dataset.theme}))if(v)url.searchParams.set(k,v);
 if(record)for(const [k,v] of Object.entries({table:record.table,record:record.id,recordScope:record.scope}))url.searchParams.set(k,v||"");
 history.replaceState(null,"",url);
}
function connection(state,label){connectionState=state;$("connection").dataset.state=state;$("connection").textContent=label}
function eventTime(e){$("event-time").textContent="Last stream event received "+new Date().toLocaleTimeString()+(e.lastEventId?" · sequence "+e.lastEventId:"")}
function staleLabel(){if(lastRead&&Date.now()-lastRead>45000)$("timestamp").textContent="Stale snapshot · last read "+new Date(lastRead).toLocaleString()}

const views={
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
 if((!missing || view==="usage") && ["overview","delivery","requirements","quality","governance","analytics","usage"].includes(view)){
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
  gridtable("Recent execution and workflow events","Sanitised central event metadata; private payloads stay in the authoritative store.",data.events||[],[["sequence","Sequence"],["timestamp","Time"],["event_type","Event"],["project_id","Workspace"]]);gridtable("Git & work readiness","Local tracked worktree observations; no remote mutations or claims.",data.projects.map(p=>({id:p.manifest.id,...p.git})),[["id","Workspace"],["status","Status"],["branch","Branch"],["head","HEAD"],["tracked_changes","Changes"]]);const p=add("Platform & environment","Native execution availability, not UAT certification.");p.append(make("pre",fmt(data.platform||"Central view only")));if(data.knowledge){const k=add("Knowledge & learning","Local inventory counts; Chroma health is not inferred.");bar(k,Object.fromEntries(Object.entries(data.knowledge).filter(([_,v])=>typeof v==="number")));k.append(make("p",data.knowledge.vector_status,"sub"))}gridtable("Current and pending tasks","Canonical priority and dependency state.",all.filter(i=>i.status!=="verified"),backlogCols);
 }else if(view==="usage"){
  const p=add("AI usage & cost","All Rig Operations (independent of workspace filter), last 31 UTC days; unavailable is not zero. Provider-reported usage only. Local estimates excluded; metered amount is not independently billed/invoice verified.");
  if(!usage){p.append(make("p","Usage source unavailable.","empty"));return}p.append(make("p","Source status: "+usage.usage_status+" · "+usage.from_utc+" – "+usage.through_utc,"sub"));
  const overall=usage.overall||{};const m=overall.metrics||{};metrics([["AI attempts",usage.usage_status==="available"?overall.attempts:"—","Deduplicated invocation records"],["Input tokens",m.input_tokens?.known_total??"—","Unknown attempts: "+(usage.usage_status==="available"?(m.input_tokens?.unknown_attempts??"—"):"—")],["Output tokens",m.output_tokens?.known_total??"—","Unknown attempts: "+(usage.usage_status==="available"?(m.output_tokens?.unknown_attempts??"—"):"—")],["Recorded metered cost",Object.entries(overall.cost_by_currency||{}).map(([k,v])=>k+" "+v.known_amount).join(" · ")||"—","Unknown cost attempts: "+(usage.usage_status==="available"?(overall.unknown_cost_attempts??"—"):"—")+" · not invoice verified"]]);const daily=(usage.daily||[]).flatMap(d=>Object.entries(d.agents).map(([agent,v])=>({id:d.day_utc+" / "+agent,day:d.day_utc,agent,attempts:v.attempts,input:v.metrics.input_tokens.known_total,output:v.metrics.output_tokens.known_total,unknown:v.metrics.input_tokens.unknown_attempts,cost:Object.entries(v.cost_by_currency||{}).map(([k,c])=>k+" "+c.known_amount).join(" · ")})));bar(p,Object.fromEntries((usage.daily||[]).map(d=>[d.day_utc,d.overall.attempts])));gridtable("Daily usage by agent","Known tokens, unknown attempts and costs in original currencies.",daily,[["day","UTC day"],["agent","Agent"],["attempts","Attempts"],["input","Input"],["output","Output"],["unknown","Unknown input"],["cost","Recorded metered cost"]]);const e=add("Execution efficiency","Actual execution state counts, no fabricated savings.");if(usage.execution_status==="available")bar(e,usage.execution_counts||{});else e.append(make("p","Execution counts unavailable.","empty"));
 }else if(view==="governance"){
  if(data.mode==="central"&&!workspace){
   if(data.localReleases===null)p.append(make("p","Local release inventory unavailable.","empty"));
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
  gridtable("Risk-based verification & standards","Declared test coverage and blocked dependencies, not certified compliance.",all,[...common,["required_tests","Required tests"],["unverified_dependencies","Dependency blockers"]]);
  const gaps=[["Critical path & float","Duration and schedule baseline required"],["Schedule variance","Approved time baseline required"],["Historical forecasts","Comparable completion history required"],["Resource capacity","Time-based allocation required"],["Probabilistic forecasts","Sufficient calibrated history required"],["What-if simulator","Approved schedule and capacity inputs required"],["Five DORA metrics","Deployment, incident and recovery records required"],["SLO & error budgets","Service telemetry and SLO targets required"],["Runtime topology","Observed runtime dependencies required"],["Product quality","Product quality measurements required"],["Risk verification","Risk-to-test evidence required"],["Requirements readiness","Available in requirements view; criterion-level readiness pending"],["Bidirectional traceability","Available in requirements view; criterion-level evidence pending"],["Requirements volatility","Historical baselines required"],["Progressive release","Promotion and rollout telemetry required"],["Standards assurance","Independent compliance evidence required"],["Benefits realisation","Approved baselines and measured outcomes required"],["Engineering maturity","Approved model and assessment evidence required"],["Knowledge & vector health","Independent live health verification required"]];
  gridtable("Analytics measurement readiness","Unavailable metrics are not zero, simulated or inferred.",gaps.map(([title,reason],i)=>({id:"SDLC-"+(i+1),title,status:"not measured / partial",reason})),[["id","View"],["title","Metric"],["status","Status"],["reason","Missing source"]]);
 }else if(view==="control"){controller()}
}
function localDelivery(container){
 const section=make("section",undefined,"controls");
 const field=(label,id,tag="input")=>{
  const e=make(tag),l=make("label",label);
  e.id="local-"+id;l.htmlFor=e.id;e.autocomplete="off";append(section,l,e);
  return e;
 };
 section.append(make("h3","Local app delivery"),make("p","Use a clean project on this Mac. Preview checks the current branches. Applying runs one local goal. Project main stays unchanged."));
 const project=field("Project ID","workspace");
 const op=field("Operation","operation","select");
 for(const [key,label] of [["build","Build and activate"],["ship","Integrate definitions and activate"],["combine","Integrate code for testing only"],["rollback","Restore previous release"],["login","Install at Mac login"]]){
  const option=make("option",label);option.value=key;op.append(option);
 }
 const idea=field("App description · leave blank for the committed brief","idea","textarea");
 idea.placeholder="Build a Workshop app. Track Name as text, Quantity as integer and Rate as money. Calculate Total as Quantity times Rate.";
 const branches=field("Thread branches · comma separated","branches");
 const port=field("Optional port · installs a persistent login service","port");
 port.type="number";port.min=1024;port.max=65535;
 const buttons=make("div",undefined,"actions"),output=make("pre","Preview a goal or check the active release.");
 output.setAttribute("role","status");output.setAttribute("aria-live","polite");
 const status=make("button","Check release"),preview=make("button","Preview goal"),apply=make("button","Approve and run once");
 append(buttons,status,preview,apply);append(section,buttons,output);container.append(section);
 let ticket=null,pending=false;
 function reset(){
  ticket=null;apply.disabled=true;
  branches.disabled=!["ship","combine"].includes(op.value);
  idea.disabled=op.value!=="build";
  port.disabled=!["build","ship","login"].includes(op.value);
  output.textContent="Preview the current selection before applying.";
 }
 section.oninput=reset;op.onchange=reset;reset();
 const inputs=[op,project,idea,branches,port];
 async function submit(action){
  if(pending)return;
  if(!token){output.textContent="Enter the owner token first.";return}
  const body={workspace:project.value.trim()};
  if(action!=="status")Object.assign(body,{operation:op.value,idea:idea.disabled?null:idea.value.trim()||null,
    port:port.disabled||!port.value?null:Number(port.value),
    branches:branches.disabled?[]:branches.value.split(",").map(v=>v.trim()).filter(Boolean)});
  if(action==="apply"){
   if(!ticket)return;
   body.ticket=ticket;
  }
  pending=true;ticket=null;
  for(const e of [...inputs,status,preview,apply])e.disabled=true;
  output.textContent=action==="apply"?"Executing the reviewed goal…":"Checking release inputs…";
  try{
   const response=await fetch("/api/control/local-"+action,{method:"POST",cache:"no-store",
    headers:{"Authorization":"Bearer "+token,"Content-Type":"application/json"},body:JSON.stringify(body)});
   const result=await response.json();
   if(response.ok&&action==="preview")ticket=result.ticket;
   output.textContent=JSON.stringify(result,null,2);
   if(response.ok&&action==="apply")queue();
  }catch{output.textContent="Connection interrupted. Check release status before attempting another action."}
  finally{
   pending=false;
   for(const e of [...inputs,status,preview])e.disabled=false;
   const text=output.textContent,review=ticket;
   reset();output.textContent=text;ticket=review;apply.disabled=!ticket;
  }
 }
 status.onclick=()=>submit("status");preview.onclick=()=>submit("preview");apply.onclick=()=>submit("apply");
}
function adamConversation(container){
 const box=make("section",undefined,"adam-chat");
 const workspace=make("input"),message=make("textarea"),log=make("div",undefined,"adam-history");
 workspace.id="chat-workspace";workspace.autocomplete="off";workspace.placeholder="orders-demo or rig-build";
 message.id="chat-message";message.maxLength=3000;message.autocomplete="off";
 message.placeholder="Describe your application, ask about a requirement or type /remember followed by a decision.";
 const label=make("label","Workspace ID"),compose=make("label","Message to Adam");
 label.htmlFor=workspace.id;compose.htmlFor=message.id;
 const info=make("p","Load a workspace to resume its conversation."),bar=make("div",undefined,"actions"),sendBar=make("div",undefined,"actions");
 info.setAttribute("role","status");log.setAttribute("role","log");log.setAttribute("aria-label","Conversation with Adam");
 const load=make("button","Load conversation"),review=make("button","Review chat access"),open=make("button","Authorise chat"),
 stop=make("button","Revoke chat"),send=make("button","Send to Adam"),weekly=make("button","Review knowledge");
 append(bar,load,review,open,stop);append(sendBar,send,weekly);
 append(box,make("h3","Talk to Adam"),make("p","Codex CLI · Workspace memory · Proposals only"),label,workspace,bar,info,log,compose,message,sendBar);
 container.append(box);
 let active=null,ticket=null,busy=false;
 const update=()=>{
  workspace.disabled=load.disabled=review.disabled=busy;
  stop.disabled=!active;open.disabled=busy||!ticket;
  weekly.disabled=busy||!active;message.disabled=send.disabled=busy||!active||active.paused||active.next_turn>12;
 };
 workspace.oninput=()=>{ticket=active=null;log.replaceChildren();message.value="";info.textContent="Load or review this workspace.";update()};
 async function post(action,extra={}){
  if(!token)throw Error("Enter your owner token first.");
  const result=await fetch("/api/control/chat-"+action,{method:"POST",cache:"no-store",
    headers:{"Content-Type":"application/json","Authorization":"Bearer "+token},
    body:JSON.stringify({workspace:workspace.value.trim(),...extra})});
  const row=await result.json();
  if(!result.ok)throw Error(row.detail||"Chat unavailable");
  return row;
 }
 function display(row){
  const user=make("article",undefined,"adam-user"),answer=make("article");
  append(user,make("b",row.remember?"You · Saved note":"You"),make("p",row.message));
  append(answer,make("b","Adam"),make("p",row.reply),make("small","Suggested specialist · "+row.consult+"   /   Retrieval · "+row.retrieval));
  if(row.citations.length)answer.append(make("p","Sources · "+row.citations.join(", ")));
  if(row.brief){
   const draft=make("button","Use in local build preview");
   answer.append(make("pre",row.brief),draft);
   draft.onclick=()=>{
    const target=$("local-workspace"),op=$("local-operation"),idea=$("local-idea");
    if(!target||!op||!idea)return;
    op.value="build";op.dispatchEvent(new Event("change"));target.value=workspace.value.trim();idea.value=row.brief;
    idea.dispatchEvent(new Event("input",{bubbles:true}));idea.focus();
   };
  }
  append(log,user,answer);log.scrollTop=log.scrollHeight;
 }
 function status(){
  info.textContent=!active?"No current authorisation. Review chat access.":active.paused?
   "An attempt is pending or stopped. Reload to check. No automatic retry.":
   (13-active.next_turn)+" turns left · expires "+new Date(active.expires_at).toLocaleString();
 }
 async function resume(){
  const data=await post("history");log.replaceChildren();data.messages.forEach(display);
  active=data.sessions[0]||null;ticket=null;status();
 }
 function task(fn){
  return async()=>{
   if(busy)return;
   busy=true;update();info.textContent="Working…";
   try{await fn()}catch(err){info.textContent=err.message+". Load conversation to check before resending."}
   finally{busy=false;update()}
  };
 }
 load.onclick=task(resume);
 review.onclick=task(async()=>{
  ticket=null;await resume();
  if(active&&!active.paused&&active.next_turn<=12){info.textContent="A session is already available. Revoke it first to renew.";return}
  const data=await post("preview");ticket=data.ticket;
  info.textContent="Authorise "+data.workspace+" for 48 hours and at most "+data.max_invocations+" Codex CLI calls. Each call can send your message, same-workspace memory and up to four excerpts from "+data.sources+" records ("+data.paths.join(", ")+"). Local search creates, updates and removes entries in this workspace’s Adam index on loopback Chroma. No project writes or paid fallback. Do not enter secrets.";
 });
 open.onclick=task(async()=>{await post("open",{ticket});ticket=null;await resume()});
 stop.onclick=async()=>{
  if(!active)return;
  try{await post("stop",{session_id:active.session_id});active=null;ticket=null;info.textContent="Chat revoked. History is retained.";update()}
  catch(err){info.textContent=err.message}
 };
 send.onclick=task(async()=>{
  const current=active;
  if(!message.value.trim()){status();return}
  info.textContent="Adam is reviewing your message and workspace context…";
  current.paused=true;
  const result=await post("send",{session_id:current.session_id,turn:current.next_turn,message:message.value});
  if(result.status==="answered"){display(result.entry);current.next_turn++;message.value=""}
  else info.textContent=JSON.stringify(result.report);
  current.paused=false;if(result.status==="answered")status();
 });
 weekly.onclick=task(async()=>{
  const result=await post("send",{session_id:active.session_id,turn:active.next_turn,message:"/review"});
  info.textContent="Weekly review · "+result.report.reviewed+" records · Duplicate titles "+JSON.stringify(result.report.duplicate_titles);
 });
 message.onkeydown=e=>{if(e.key==="Enter"&&(e.metaKey||e.ctrlKey)){e.preventDefault();send.click()}};
 update();
}
function controller(){
 const p=add("Owner access","Start central monitor with --enable-controls. Copy the process-local token; it stays in this tab's memory.");
 if(!config||!config.enabled){p.append(make("p","Controls disabled. Read-only monitoring remains available.","alert"));return}
 const container=make("div",undefined,"controls");p.append(container);
 const field=(label,id,type="text")=>{const l=make("label",label);l.htmlFor=id;const i=make("input");i.id=id;i.type=type;i.autocomplete="off";append(container,l,i);return i};
 const password=field("Local owner token","owner-token","password");password.value=token;password.oninput=()=>{token=password.value};
 if(config.operations?.includes("chat-preview"))adamConversation(container);
 if(config.operations?.includes("local-preview"))localDelivery(container);
 const label=make("label","Adam request · structured JSON");label.htmlFor="adam-request";const area=make("textarea");area.id="adam-request";area.placeholder='{"request_id":"demo-01","workspace_id":"demo","intent":"new_project"}';append(container,label,area);
 const digest=field("Reviewed request digest","request-digest");digest.value=requestDigest;const session=field("Session or batch ID","session-id"),goal=field("Exact reviewed native envelope digest","goal-digest"),out=make("pre","No control operation submitted.");
 const actions=make("div",undefined,"actions");out.setAttribute("role","status");out.setAttribute("aria-live","polite");container.append(actions,out);
 async function call(action,body){if(!token){out.textContent="Owner token required.";return}if(!["preview-request","status","package-status","package-lesson","batch-status","review-goal"].includes(action)&&!confirm("Authorise "+action+" through Rig's existing controls?"))return;out.textContent="Running "+action+"…";try{const r=await fetch("/api/control/"+action,{method:"POST",headers:{"Content-Type":"application/json","Authorization":"Bearer "+token},body:JSON.stringify(body)});const d=await r.json();out.textContent=JSON.stringify(d,null,2);if(action==="preview-request"&&d.digest){requestDigest=d.digest;digest.value=d.digest}if(action==="review-goal"&&d.digest)out.textContent+="\nReview the exact private file on disk before manually entering its digest.";if(!r.ok)return;queue()}catch(e){out.textContent="Controller unavailable: "+e.message}}
 function button(label,action,body){const b=make("button",label);b.onclick=async()=>{b.disabled=true;try{await call(action,body())}catch(e){out.textContent="Invalid input: "+e.message}finally{b.disabled=false}};actions.append(b)}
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
  document.querySelectorAll("[data-central]").forEach(e=>e.hidden=data.mode!=="central");
  if(data.mode!=="central"&&["usage","control"].includes(view))navigate("overview",false);
  if(data.mode==="central"){if(view==="usage")usage=await fetch("/api/observability").then(r=>r.ok?r.json():null).catch(()=>null);if(config===null)config=await fetch("/api/control/config").then(r=>r.ok?r.json():null).catch(()=>null)}
  if(requested!==workspace){queued=true;return}
  $("notice").replaceChildren();const warnings=data.projects.flatMap(p=>p.warnings);if(warnings.length)$("notice").append(make("div",warnings.join(" · "),"alert"));
  const signature=JSON.stringify([view,workspace,data.projects,data.agents,data.skills,data.tools,data.sessions,data.events,data.approvals,data.platform,data.knowledge,data.ci_observations,data.commissioning,data.localReleases,usage,config]);
  if(signature!==currentSignature||!$("panels").children.length){
   if($("detail").open||$("panels").contains(document.activeElement)||view==="control"&&$("owner-token"))pendingRender=true;
   else{currentSignature=signature;render()}
  }
  if(deepRecord&&!$("detail").open){$("notice").append(make("div","Requested record not present in the current scope or view.","alert"));deepRecord=null;syncURL()}
  if(connectionState==="resync")connection("connected","Stream connected · snapshot reconciled");
  if(!deepRecord&&!$("detail").open)syncURL();
 }catch(e){if(requested===workspace){$("notice").replaceChildren(make("div","Unable to refresh: "+e.message+". Last displayed records may be stale.","alert"));$("timestamp").textContent=lastRead?"Stale snapshot · last read "+new Date(lastRead).toLocaleString():"Source unavailable"}}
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
$("panels").addEventListener("focusout",()=>setTimeout(()=>{if(pendingRender&&!$("panels").contains(document.activeElement)&&!$("detail").open&&view!=="control"){pendingRender=false;render()}},0));
function connect(){
 source=new EventSource("/api/events");source.onopen=()=>{connection("resync","Stream connected · reconciling");queue()};
 source.onerror=()=>connection("disconnected","Stream disconnected · snapshot fallback");
 for(const name of ["snapshot","resync"]){source.addEventListener(name,e=>{eventTime(e);connection("resync","Resynchronising snapshot");queue()})}
 for(const event of ["workspace.created","backlog.updated","requirements.updated","execution.started","execution.completed","execution.updated","ai.invocation.completed","workflow.updated"])source.addEventListener(event,e=>{eventTime(e);queue()})
}
setPresentation(initial.get("presentation"),initial.get("theme"));
view=views[initial.get("view")]?initial.get("view"):"overview";
for(const el of $("nav").querySelectorAll("button")){el.removeAttribute("aria-current");if(el.dataset.view===view)el.setAttribute("aria-current","page")}
load();connect();setInterval(()=>{staleLabel();if(!document.hidden)queue()},15000);

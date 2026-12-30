// Sarratum presentation-side deterministic helpers. No I/O, authority, model or mutation.
const centralKinds=new Set(['ai_usage','ai_cost','ai_provider_model']);
const states=new Set(['verified','proposed','active','blocked']);
const fail=m=>{throw new TypeError(m)};
const finite=n=>typeof n==='number'&&Number.isFinite(n);
export function coverage(n,d){
  if(!Number.isSafeInteger(n)||!Number.isSafeInteger(d)||n<0||d<0||n>d)fail('invalid coverage counts');
  return d===0?null:100*n/d;
}
export function leafCounts(items){
  if(!Array.isArray(items))fail('backlog is not array');
  const seen=new Set(),totals={verified:0,proposed:0,active:0,blocked:0,other:0,total:0};
  function visit(row){if(!row||typeof row.id!=='string'||!row.id)fail('invalid task ID');if(seen.has(row.id))fail('duplicate canonical ID: '+row.id);seen.add(row.id);
    if(row.subtasks!==undefined&&!Array.isArray(row.subtasks))fail('invalid subtasks');
    if(row.subtasks?.length){row.subtasks.forEach(visit);return}
    totals.total++;totals[states.has(row.status)?row.status:'other']++;
  }
  items.forEach(visit);return Object.freeze({...totals,declaredVerificationPct:coverage(totals.verified,totals.total)});
}
export function releaseCoverage(linkedIds,leafStatuses){
  if(!Array.isArray(linkedIds)||!(leafStatuses instanceof Map))fail('invalid release references');
  if(linkedIds.some(id=>typeof id!=='string'||!id))fail('invalid release ID');
  const unique=[...new Set(linkedIds)],unresolved=unique.filter(id=>!leafStatuses.has(id));
  const verified=unique.filter(id=>leafStatuses.get(id)==='verified').length;
  return {verified,linked:unique.length,unresolved,percent:unresolved.length?null:coverage(verified,unique.length)};
}
// Schema validation belongs to the existing contract validator. This is a second,
// presentation-layer semantic guard only. It cannot authorize or redact a server payload.
export function assertPresentationSemantics(p){
  if(p?.schema_version!=='sarratum.presentation/v1'||!['operations','workspace'].includes(p?.scope?.kind)||!p.scope.id||!Number.isSafeInteger(p.revision)||p.revision<0)fail('invalid projection envelope');
  if(!Array.isArray(p.metrics)||!Array.isArray(p.records)||!Array.isArray(p.relationships))fail('invalid arrays');
  for(const items of [p.metrics,p.records]){
    const ids=new Set();for(const item of items){if(!item?.id||ids.has(item.id))fail('duplicate/invalid presentation ID');ids.add(item.id);
      if(!['engineering',...centralKinds].includes(item.kind))fail('unknown data classification');
      if(p.scope.kind==='workspace'&&centralKinds.has(item.kind))fail('central-only data in workspace projection');
      if(!item.evidence?.ref||!item.evidence?.source)fail('missing evidence');
    }
  }
  for(const m of p.metrics){
    if(['unknown','unavailable'].includes(m.availability)){if(m.value!==null)fail('unavailable metric is not null')}
    else if(!['available','stale','simulated'].includes(m.availability)||!finite(m.value))fail('invalid numeric metric');
    if((m.availability==='simulated')!==(m.evidence.kind==='simulated'))fail('simulation label mismatch');
    if(m.numerator!==undefined||m.denominator!==undefined){if(m.numerator===undefined||m.denominator===undefined)fail('missing ratio field');const expected=coverage(m.numerator,m.denominator);if(m.unit==='percent'&&m.value!==null&&(expected===null||Math.abs(m.value-expected)>1e-8))fail('ratio mismatch');if(expected===null&&m.value!==null)fail('zero denominator cannot display value')}
  }
  const ids=new Set(p.records.map(r=>r.id)),edges=new Set();
  for(const e of p.relationships){if(!ids.has(e.from)||!ids.has(e.to))fail('unresolved edge endpoint');if(e.from===e.to)fail('self edge');if(!e.evidence?.ref||!['prerequisite','membership','traceability'].includes(e.kind))fail('invalid edge');const k=JSON.stringify([e.from,e.to,e.kind]);if(edges.has(k))fail('duplicate edge');edges.add(k)}
  return p;
}
export function attentionOrder(records){const rank={exception:0,attention:1,normal:2,unknown:3};return records.map((r,i)=>({r,i})).sort((a,b)=>(rank[a.r.severity]??3)-(rank[b.r.severity]??3)||a.i-b.i).map(x=>x.r)}
export function chooseComposition({purpose,mode='living'}){
 if(mode==='inspector')return 'inspector';
 return ({executive:'observatory',collection:'gallery',progression:'atlas',hierarchy:'spatial-canvas',dependency:'atlas',precision:'gallery'})[purpose]??'spatial-canvas';
}
export function motionProfile({mode='living',override='auto',reduced=false,hidden=false}={}){
 if(reduced||hidden||override==='still'||mode==='inspector')return {speed:0,intensity:0,parallax:0,maxFps:0};
 if(mode==='contemplative'||override==='calm')return {speed:.75,intensity:.25,parallax:.82,maxFps:30};
 return {speed:1.15,intensity:.60,parallax:.82,maxFps:30};
}
// Accept already reconciled, validated snapshot revisions. Do not impose contiguous
// sequence on filtered events. Actual SSE replay and resync remain controller-owned.
export function compareSnapshot(current,incoming){
 assertPresentationSemantics(incoming);
 if(!current)return {action:'initial',snapshot:incoming};
 if(current.scope.kind!==incoming.scope.kind||current.scope.id!==incoming.scope.id)return {action:'scope_mismatch',snapshot:current};
 if(incoming.revision<current.revision)return {action:'older',snapshot:current};
 if(incoming.revision===current.revision)return {action:'same_revision',snapshot:current}; // adapter must reject conflicting content upstream
 return {action:'advance',snapshot:incoming};
}
export function contrastRatio(a,b){
 const lin=h=>{const v=parseInt(h,16)/255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4};
 const luminance=s=>{if(!/^#[0-9a-f]{6}$/i.test(s))fail('solid six-digit hex required');return .2126*lin(s.slice(1,3))+.7152*lin(s.slice(3,5))+.0722*lin(s.slice(5,7))};
 const x=luminance(a),y=luminance(b);return (Math.max(x,y)+.05)/(Math.min(x,y)+.05);
}

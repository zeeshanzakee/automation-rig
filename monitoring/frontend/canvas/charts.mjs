// Portable, data-driven geometry starter. Reference design (Study 07) is the art
// direction; production frontend owns accessibility, time/state and source adapter.
import {coverage} from './core.mjs';
const err=m=>{throw new TypeError(m)};
const num=n=>Number.isFinite(n)&&n>=0;
const scale=(n,max)=>max>0?n/max:0;
const checkRows=rows=>{if(!Array.isArray(rows))err('rows required');const ids=new Set();for(const r of rows){if(!r?.id||!r.label||ids.has(r.id))err('invalid or duplicate chart row');ids.add(r.id)}return rows};
export function chartModel(spec){
 const family=spec?.family,rows=checkRows(spec.rows),caption=String(spec.caption??'');
 if(!'ABCDEFGH'.includes(family)||typeof family!=='string'||family.length!==1)err('unknown family');
 const mk=(r,n,extra={})=>({id:r.id,label:r.label,value:n,unit:r.unit??spec.unit??'',...extra});
 if(family==='A'||family==='B'){
   const marks=rows.map(r=>{if(r.numerator===null||r.denominator===null){if(r.numerator!==null||r.denominator!==null)err('partial ratio');return mk(r,null,{fraction:null})}const p=coverage(r.numerator,r.denominator);return mk(r,p,{fraction:p===null?null:p/100,numerator:r.numerator,denominator:r.denominator})});if(family==='A'&&marks.length!==1)err('orbital indicator needs exactly one measure');return {family,caption,marks,max:100};
 }
 if(family==='C'||family==='G'){
   const ids=new Set(rows.map(r=>r.id)),seen=new Set();
   if(!Array.isArray(spec.edges))err('explicit edges required');
   const expected=family==='G'?'membership':'prerequisite';
   const edges=spec.edges.map(e=>{if(!ids.has(e.from)||!ids.has(e.to)||e.from===e.to||e.kind!==expected||!e.evidenceRef)err('invalid source edge');const k=JSON.stringify([e.from,e.to]);if(seen.has(k))err('duplicate edge');seen.add(k);return {...e}});
   if(family==='G'){const parent=new Map();for(const e of edges){if(parent.has(e.to))err('multiple hierarchy parents');parent.set(e.to,e.from)}for(const id of ids){const path=new Set();let current=id;while(parent.has(current)){if(path.has(current))err('hierarchy cycle');path.add(current);current=parent.get(current)}}}
   return {family,caption,marks:rows.map(r=>mk(r,null,{description:r.description??''})),edges};
 }
 if(family==='D'){
   if(spec.semantics!=='allocation')err('this starter supports stock allocation only; operational events use source event component');if(rows.some(r=>!Number.isSafeInteger(r.value)||r.value<0))err('allocation requires exact nonnegative counts');const total=rows.reduce((s,r)=>s+r.value,0);if(!Number.isSafeInteger(total))err('allocation overflow');return {family,caption,marks:rows.map(r=>mk(r,r.value,{fraction:total?r.value/total:null})),total};
 }
 if(family==='E'){
   const sorted=[...rows].sort((a,b)=>String(a.date).localeCompare(String(b.date)));if(sorted.some(r=>(!/^\d{4}-\d{2}-\d{2}$/.test(r.date)||!Number.isFinite(Date.parse(r.date))||new Date(r.date).toISOString().slice(0,10)!==r.date)||r.value!==null&&!num(r.value)))err('invalid dated observation');if(new Set(sorted.map(r=>r.date)).size!==sorted.length)err('duplicate day requires source aggregation');const max=Math.max(0,...sorted.map(r=>r.value??0));return {family,caption,marks:sorted.map(r=>mk(r,r.value,{date:r.date,fraction:r.value===null?null:scale(r.value,max)})),max};
 }
 if(family==='F'){
   if(rows.some(r=>typeof r.row!=='string'||typeof r.column!=='string'||r.value!==null&&!num(r.value)))err('invalid matrix');const keys=rows.map(r=>JSON.stringify([r.row,r.column]));if(new Set(keys).size!==keys.length)err('duplicate matrix cell');const max=Math.max(0,...rows.map(r=>r.value??0));return {family,caption,marks:rows.map(r=>mk(r,r.value,{row:r.row,column:r.column,fraction:r.value===null?null:scale(r.value,max)})),max};
 }
 if(rows.some(r=>r.value!==null&&!num(r.value)))err('invalid comparable measure');
 const units=new Set(rows.filter(r=>r.value!==null).map(r=>r.unit??spec.unit));if(units.size>1||units.has(undefined))err('incomparable units');
 const max=Math.max(0,...rows.map(r=>r.value??0));return {family,caption,marks:rows.map(r=>mk(r,r.value,{fraction:r.value===null?null:scale(r.value,max)})),max};
}
// Exact chart alternative uses textContent. Caller creates stable selection controls and
// a chart whose accessible alternative remains visible/reachable, not canvas alone.
export function renderExactTable(table,model,onSelect){
 const doc=table.ownerDocument;table.replaceChildren();const caption=doc.createElement('caption');caption.textContent=model.caption;table.append(caption);
 const thead=doc.createElement('thead'),head=doc.createElement('tr');for(const v of ['Record','Exact value']){const th=doc.createElement('th');th.scope='col';th.textContent=v;head.append(th)}thead.append(head);table.append(thead);const body=doc.createElement('tbody');
 for(const mark of model.marks){const tr=doc.createElement('tr'),td=doc.createElement('td'),value=doc.createElement('td');const b=doc.createElement('button');b.type='button';b.textContent=mark.label;b.addEventListener('click',()=>onSelect?.(mark.id));td.append(b);value.textContent=mark.value===null?(model.family==='C'||model.family==='G'?'Relationship record':'Unavailable'):('numerator'in mark?mark.numerator+' / '+mark.denominator+' ('+mark.value.toFixed(1)+'%)':String(mark.value)+' '+mark.unit);tr.append(td,value);body.append(tr)}
 for(const e of model.edges??[]){const tr=doc.createElement('tr'),a=doc.createElement('td'),b=doc.createElement('td');a.textContent=e.from+' → '+e.to;b.textContent=e.kind+' · '+e.evidenceRef;tr.append(a,b);body.append(tr)}table.append(body);
}

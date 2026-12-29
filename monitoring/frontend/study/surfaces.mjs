import {chartModel, renderExactTable} from './charts.mjs';

const element=(tag,text)=>{
  const node=document.createElement(tag);
  if(text!==undefined) node.textContent=text;
  return node;
};
function shape(parent,tag,attrs,text){
  const node=document.createElementNS('http://www.w3.org/2000/svg',tag);
  for(const [key,value] of Object.entries(attrs)) node.setAttribute(key,String(value));
  if(text!==undefined) node.textContent=text;
  parent.append(node);
  return node;
}
const short=s=>s.length>30?s.slice(0,29)+'…':s;
function panel(root,spec){
  if(!spec.rows.length)return;
  const model=chartModel(spec), marks=model.marks, family=model.family;
  const box=element('section'), details=element('details'),table=element('table');
  box.className='panel study-chart';box.dataset.family=family;
  const note=element('p','Select a record in the exact values table for details.');
  note.setAttribute('aria-live','polite');
  box.append(element('h2',spec.caption));
  const h=family==='A'||family==='E'?210:Math.max(110,marks.length*32+26);
  const svg=shape(box,'svg',{viewBox:'0 0 640 '+h,'aria-hidden':true,fill:'currentColor'});
  const gold='var(--sr-gold)',green='var(--sr-green)';
  const y=i=>i*32+24;
  if(family==='A'){
    const mark=marks[0];
    for(const r of [66,82,94])shape(svg,'circle',{cx:320,cy:104,r,fill:'none',stroke:gold,'stroke-opacity':.34});
    shape(svg,'circle',{cx:320,cy:104,r:82,fill:'none',stroke:green,'stroke-width':7,pathLength:100,'stroke-dasharray':(mark.value??0)+' 100',transform:'rotate(-90 320 104)'});
    shape(svg,'text',{x:320,y:111,'font-size':27,'text-anchor':'middle'},mark.value===null?'—':mark.value.toFixed(1)+'%');
  }else if(model.edges){
    const order=new Map(marks.map((m,i)=>[m.id,i]));
    for(const edge of model.edges){
      const a=y(order.get(edge.from)),b=y(order.get(edge.to));
      const bend=Math.min(611,350+Math.abs(a-b)*.6);
      shape(svg,'path',{d:'M310 '+a+' C'+bend+' '+a+' '+bend+' '+b+' 310 '+b,stroke:gold,fill:'none','stroke-opacity':.6});
      shape(svg,'circle',{cx:315,cy:b,r:3,fill:green});
    }
    marks.forEach((m,i)=>shape(svg,'text',{x:12,y:y(i)+5},short(m.label)));
  }else if(family==='E'){
    let last=null;
    marks.forEach((m,i)=>{
      const x=30+580*i/Math.max(1,marks.length-1),cy=168-140*m.fraction;
      if(m.value===null){last=null;return}
      if(last)shape(svg,'line',{x1:last.x,y1:last.cy,x2:x,y2:cy,stroke:gold,'stroke-width':2});
      shape(svg,'circle',{cx:x,cy,r:4,fill:green});last={x,cy};
      if(!i||i===marks.length-1)shape(svg,'text',{x:i?620:20,y:198,'text-anchor':i?'end':'start'},m.label);
    });
  }else{
    marks.forEach((m,i)=>{
      const cy=y(i),w=240*(m.fraction??0);
      shape(svg,'text',{x:10,y:cy+4},short(m.label));
      if(family==='F'){
        for(let k=0;k<12;k++)shape(svg,'rect',{x:295+20*k,y:cy-10,width:14,height:15,fill:green,opacity:k<w/20?1:.12});
      }else{
        shape(svg,'path',{d:'M295 '+cy+'h240',stroke:gold,'stroke-opacity':.2});
        shape(svg,'rect',{x:295,y:cy-4,width:w,height:8,rx:4,fill:family==='D'?green:gold});
        if(family==='B') shape(svg,'circle',{cx:295+w,cy,r:6,fill:green});
      }
      shape(svg,'text',{x:625,y:cy+4,'text-anchor':'end'},m.value===null?'—':family==='B'?m.value.toFixed(1)+'%':m.value);
    })
  }
  table.className='sr-table';
  renderExactTable(table,model,id=>{
    const mark=marks.find(m=>m.id===id);
    if(mark)note.textContent=mark.label+' · '+(mark.description||(mark.value??'Unavailable'));
  });
  details.append(element('summary','Exact values and sources'),table,note);box.append(details);root.append(box);
}
export function paint(root,view,items,days){
  if(view==='usage'){
    panel(root,{family:'E',caption:'Provider attempts by UTC day',rows:days.map(d=>({id:d.day_utc,label:d.day_utc,date:d.day_utc,value:d.overall.attempts,unit:'attempts'}))});
    return;
  }
  if(!items.length)return;
  const grouped=new Map(),states=new Map(),ids=new Set();
  for(const item of items){
    const owner=item.owner||'Unassigned',state=item.status||'unknown';
    if(!grouped.has(owner))grouped.set(owner,{id:owner,label:owner,numerator:0,denominator:0});
    const row=grouped.get(owner);row.denominator++;row.numerator+=Number(state==='verified');
    states.set(state,(states.get(state)||0)+1);
    ids.add(item.workspace+'/'+item.id);
  }
  if(view==='overview')panel(root,{family:'D',caption:'Leaf allocation by current state',semantics:'allocation',unit:'tasks',rows:Array.from(states,([id,value])=>({id,label:id,value}))});
  if(view==='quality')panel(root,{family:'A',caption:'Leaves with evidence references · freshness unverified',rows:[{id:'refs',label:'Evidence references',numerator:items.filter(i=>i.evidence_ref||i.implementation_evidence_ref).length,denominator:items.length}]});
  if(view==='delivery')panel(root,{family:'B',caption:'Declared verification by owner',rows:[...grouped.values()]});
  if(view==='governance')panel(root,{family:'H',caption:'Blocked leaves by owner',unit:'tasks',rows:[...grouped.keys()].map(id=>({id,label:id,value:items.filter(i=>(i.owner||'Unassigned')===id&&i.status==='blocked').length}))});
  if(view==='analytics')panel(root,{family:'F',caption:'Unverified task count by owner',unit:'tasks',rows:[...grouped.values()].map(m=>({...m,row:m.id,column:'unverified',value:m.denominator-m.numerator}))});
  if(view==='requirements'||view==='delivery'){
    const tree=view==='requirements',nodes=new Map(),edges=[];
    for(const item of items){
      const to=item.workspace+'/'+item.id;
      for(const ref of tree?[item.parent_id]:Array.isArray(item.dependencies)?item.dependencies:[]){
        const from=item.workspace+'/'+ref;
        if(typeof ref!=='string'||!ref||(!tree&&!ids.has(from))||from===to)continue;
        if(edges.some(e=>e.from===from&&e.to===to))continue;
        nodes.set(from,{id:from,label:from});nodes.set(to,{id:to,label:to});
        edges.push({from,to,kind:tree?'membership':'prerequisite',evidenceRef:to+(tree?' parent_id':' dependencies')});
        if(edges.length===12)break;
      }
      if(edges.length===12)break;
    }
    panel(root,{family:tree?'G':'C',caption:(tree?'Parent → leaf':'Prerequisite → dependent')+' · first 12 linked pairs',rows:[...nodes.values()],edges});
  }
}

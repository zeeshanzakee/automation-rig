import {chartModel} from './charts.mjs';
import {artSphere} from './art.mjs';
const TAU=Math.PI*2;
export const format=n=>n===null||n===undefined?'Unavailable':typeof n==='number'?new Intl.NumberFormat('en-AU',{maximumFractionDigits:2}).format(n):String(n);
export const familyNames={A:'Orbital indicator',B:'Progress landscape',C:'Intelligence network',D:'Flow sculpture',E:'Temporal landscape',F:'Intelligence matrix',G:'Decomposition sculpture',H:'Precision visualisation'};
const colors=day=>day?{ink:'#28372d',muted:'#52695d',line:'#a7b8a8',gold:'#785a28',green:'#3c7553',red:'#a2453e',gray:'#b6c3b5',base:'#f6f3e9',soft:'#e5ebe0'}:{ink:'#efebdd',muted:'#b0beb5',line:'#344a40',gold:'#d9bd8a',green:'#a1c9af',red:'#e3a79c',gray:'#496159',base:'#111e1b',soft:'#233b30'};
const elt=(d,k,t)=>{const e=d.createElement(k);if(t!==undefined)e.textContent=t;return e};
export function exactValue(m){return m.value===null?'Unavailable':m.numerator!==undefined?format(m.numerator)+' / '+format(m.denominator)+' ('+format(m.value)+'%)':format(m.value)+(m.unit?' '+m.unit:'');}
export function chartHeight(model){let n=model.marks.length;switch(model.family){case'A':return 340;case'B':case'H':return Math.max(210,70+n*58);case'C':return Math.max(340,Math.ceil(n/3)*115+60);case'D':return Math.max(340,n*54+80);case'E':return 340;case'F':return 90+Math.max(1,new Set(model.marks.map(m=>m.row)).size)*77;case'G':return Math.max(280,n*61+70);default:return 340}}
export function paintChart(c,model,{day=false,selected=null,scale=1}={}){
 const W=760*scale,H=chartHeight(model)*scale,rect=c.getBoundingClientRect();if(!rect.width)return;
 const dpr=Math.min(globalThis.devicePixelRatio||1,1.7),x=c.getContext('2d');c.width=Math.round(rect.width*dpr);c.height=Math.round(rect.width*H/W*dpr);c.style.aspectRatio=W+'/'+H;
 x.setTransform(c.width/W,0,0,c.height/H,0,0);x.clearRect(0,0,W,H);x.scale(scale,scale);
 const w=W/scale,h=H/scale,C=colors(day),m=model.marks,f=model.family;let hits=[];c._srHits=hits;c._srLogical=[w,h];
 const text=(s,a,b,size=13,col=C.ink,align='left',font='SRInter')=>{x.font=size+'px '+font+', system-ui';x.fillStyle=col;x.textAlign=align;x.textBaseline='middle';x.fillText(String(s),a,b)};
 const line=(a,b,d,e,col=C.line,width=.7,dash=[])=>{x.beginPath();x.moveTo(a,b);x.lineTo(d,e);x.setLineDash(dash);x.strokeStyle=col;x.lineWidth=width;x.stroke();x.setLineDash([])};
 const ell=(a,b,rx,ry,col=C.line,lw=.65,rot=0)=>{x.beginPath();x.ellipse(a,b,Math.max(.1,rx),Math.max(.1,ry),rot,0,TAU);x.strokeStyle=col;x.lineWidth=lw;x.stroke()};
 const dot=(a,b,r,col)=>{x.beginPath();x.arc(a,b,r,0,TAU);x.fillStyle=col;x.fill()};
 const box=(a,b,W,H,col,border)=>{if(W<=0||H<=0)return;x.fillStyle=col;x.fillRect(a,b,W,H);if(border){x.strokeStyle=border;x.lineWidth=.7;x.strokeRect(a,b,W,H)}};
 const glow=(a,b,r,col)=>{let g=x.createRadialGradient(a,b,0,a,b,r);g.addColorStop(0,col);g.addColorStop(1,'transparent');x.fillStyle=g;x.fillRect(0,0,w,h)};
 const cut=(s,max=26)=>String(s).length>max?String(s).slice(0,max-1)+'…':String(s);
 const sel=(v)=>v.id===selected?C.gold:C.green,hit=(v,a,b,W,H)=>hits.push({id:v.id,a,b,w:W,h:H});
 const arrow=(a,b,d,e,col)=>{line(a,b,d,e,col,1.3);let t=Math.atan2(e-b,d-a);x.beginPath();x.moveTo(d,e);x.lineTo(d-8*Math.cos(t-.55),e-8*Math.sin(t-.55));x.lineTo(d-8*Math.cos(t+.55),e-8*Math.sin(t+.55));x.closePath();x.fillStyle=col;x.fill()};
 const title=cut(model.caption,75);text(title,24,18,12,C.muted);
 glow(w*.55,h*.45,Math.min(w,h)*.85,day?'rgba(83,120,86,.11)':'rgba(126,171,144,.13)');
 for(let j=0;j<18;j++)ell(w*.52,h*.45,w*(.22+j*.014),h*(.15+j*.009),day?'rgba(82,105,81,.055)':'rgba(163,198,174,.055)',.48,-.45+j*.04);
 if(!m.length){text('No observations returned',w/2,h/2,16,C.muted,'center');return}
 if(f==='A'){
  const v=m[0],a=w*.32,b=h*.50,r=93;for(let i=0;i<22;i++)ell(a,b,r*(.8+i*.048),r*(.40+i*.035),day?'rgba(72,103,77,.12)':'rgba(169,200,178,.12)',.50,i*.23);
  artSphere(x,a,b,64,day);ell(a,b,r,r,C.gray,5);if(v.fraction!==null){x.beginPath();x.arc(a,b,r,-Math.PI/2,-Math.PI/2+TAU*v.fraction);x.strokeStyle=C.green;x.lineWidth=5;x.stroke();const ang=-Math.PI/2+TAU*v.fraction;dot(a+r*Math.cos(ang),b+r*Math.sin(ang),4,C.gold)}
  text(v.value===null?'—':format(v.value)+'%',a,b,30,'#28372d','center','SRNexus');line(a+r+12,b,w*.56,b,C.line);text(cut(v.label,35),w*.57,b-36,14);text(v.value===null?'Unavailable':format(v.numerator)+' / '+format(v.denominator),w*.57,b,32,C.gold,'left','SRNexus');text('Exact values below',w*.57,b+34,12,C.muted);hit(v,0,40,w,h-55);return
 }
 if(f==='B'||f==='H'){
  const a=w*.35,b=w*.53,max=f==='B'?100:model.max;for(let k=0;k<=4;k++){const xx=a+b*k/4;line(xx,40,xx,h-28,C.line,.65,k?[3,5]:[]);text(format(max*k/4)+(f==='B'?'%':''),xx,h-13,11,C.muted,'center')}
  m.forEach((v,i)=>{let yy=46+i*58,len=b*(v.fraction??0);text(cut(v.label,27),20,yy+8,13);text(exactValue(v),20,yy+27,11,C.muted);if(v.value===null){text('Unavailable',a+12,yy+16,13,C.muted);hit(v,10,yy-5,w-20,52);return}for(let j=3;j>0;j--)box(a+j*1.4,yy+8+j*3,b,16,C.soft,C.line);box(a,yy+8,b,16,C.gray);if(len>0){let g=x.createLinearGradient(a,yy,a,yy+18);g.addColorStop(0,sel(v));g.addColorStop(1,day?'#839e83':'#436b54');box(a,yy+8,len,16,g);box(a,yy+8,len,1,sel(v))}if(f==='B')dot(a+len,yy+16,4,sel(v));if(v.id===selected)glow(a+len,yy+16,42,day?'rgba(159,121,51,.14)':'rgba(224,195,140,.13)');hit(v,10,yy-5,w-20,52)});return
 }
 if(f==='C'){
  const p=new Map(),cols=Math.min(3,m.length),dx=(w-100)/cols;m.forEach((v,i)=>{let a=50+dx*(i%cols+.5),b=80+Math.floor(i/cols)*115+(i%2)*8;p.set(v.id,[a,b])});
  for(const e of model.edges){const [a,b]=p.get(e.from),[d,g]=p.get(e.to),dd=Math.hypot(d-a,g-b),ux=(d-a)/dd,uy=(g-b)/dd;arrow(a+ux*47,b+uy*27,d-ux*47,g-uy*27,e.from===selected||e.to===selected?C.gold:C.muted)}
  m.forEach(v=>{const [a,b]=p.get(v.id);for(let j=1;j<6;j++)ell(a,b,48+j*6,24+j*4,C.line,.5,j*.15);box(a-63,b-23,126,46,C.base,v.id===selected?C.gold:C.line);text(cut(v.label,19),a,b-5,12,C.ink,'center');if(v.id!==v.label)text(cut(v.id,20),a,b+12,10,C.muted,'center','monospace');hit(v,a-65,b-25,130,50)});return
 }
 if(f==='D'){
  const total=model.total,a=115,b=w*.70,top=57,gap=38,span=h-105-gap*Math.max(0,m.length-1);let sy=top,ty=top;const palette=[C.green,C.gray,C.gold,C.red];text(format(total),20,h*.48,30,C.gold,'left','SRNexus');text('records',22,h*.48+25,11,C.muted);
  m.forEach((v,i)=>{let th=total?span*v.value/total:0,cy=ty+th/2,ey=ty,col=v.id===selected?C.gold:palette[i%4];if(th>0){let g=x.createLinearGradient(a,0,b,0);g.addColorStop(0,C.gray);g.addColorStop(1,col);x.beginPath();x.moveTo(a,sy);x.bezierCurveTo(a+130,sy,b-130,ey,b,ey);x.lineTo(b,ey+th);x.bezierCurveTo(b-130,ey+th,a+130,sy+th,a,sy+th);x.closePath();x.fillStyle=g;x.fill();if(v.id===selected){x.strokeStyle=C.gold;x.lineWidth=.7;x.stroke()}for(let k=1;k<5;k++){let q=th*k/5;x.beginPath();x.moveTo(a,sy+q);x.bezierCurveTo(a+130,sy+q,b-130,ey+q,b,ey+q);x.strokeStyle=day?'rgba(70,95,73,.12)':'rgba(220,240,220,.10)';x.lineWidth=.5;x.stroke()}}line(b,cy,b+13,cy,col);dot(b+13,cy,2.6,col);text(cut(v.label,22),b+20,cy-6,13);text(format(v.value)+' · '+(v.fraction===null?'—':format(v.fraction*100)+'%'),b+20,cy+12,11,C.muted);hit(v,b-10,cy-19,w-b+10,38);sy+=th;ty+=th+gap});return
 }
 if(f==='E'){
  const a=60,b=h-38,ww=w-90,hh=h-90; const times=m.map(v=>Date.parse(v.date)),lo=Math.min(...times),hi=Math.max(...times),max=model.max;for(let k=0;k<=4;k++){let yy=b-hh*k/4;line(a,yy,a+ww,yy,C.line,.7,k?[3,5]:[]);text(format(max*k/4),a-12,yy,11,C.muted,'right')}
  const gap=Math.min(47,ww/Math.max(2,m.length)*.58);m.forEach((v,i)=>{let xx=hi===lo?a+ww/2:a+30+(ww-60)*(times[i]-lo)/(hi-lo),yy=b-hh*(v.fraction??0);if(v.value===null){text('—',xx,b-18,16,C.muted,'center')}else{let g=x.createLinearGradient(0,yy,0,b);g.addColorStop(0,sel(v));g.addColorStop(1,'transparent');x.beginPath();x.moveTo(xx-gap/2,b);x.lineTo(xx-gap/2,yy+5);x.quadraticCurveTo(xx,yy-3,xx+gap/2,yy+5);x.lineTo(xx+gap/2,b);x.closePath();x.fillStyle=g;x.fill();line(xx,yy,xx,b,sel(v),.8);for(let j=1;j<7;j++)ell(xx,b-(b-yy)*j/7,gap*.48,4,C.line,.55);dot(xx,yy,4,sel(v));text(format(v.value),xx,yy-14,13,C.ink,'center','SRNexus')}if(m.length<9||i===0||i===m.length-1||v.id===selected)text(v.date.slice(5),xx,b+15,11,C.muted,'center');hit(v,xx-Math.max(10,gap/2),40,Math.max(20,gap),h-52)});return
 }
 if(f==='F'){
  const rows=[...new Set(m.map(v=>v.row))],cols=[...new Set(m.map(v=>v.column))],a=150,cw=(w-a-22)/cols.length,ch=65;cols.forEach((v,i)=>text(cut(v,20),a+(i+.5)*cw,43,12,C.muted,'center'));rows.forEach((r,i)=>text(cut(r,18),16,78+i*77+ch/2,13));
  m.forEach(v=>{let xx=a+cols.indexOf(v.column)*cw,yy=78+rows.indexOf(v.row)*77;box(xx,yy,cw-7,ch,C.soft,v.id===selected?C.gold:C.line);if(v.fraction!==null&&v.fraction>0){let g=x.createRadialGradient(xx+cw/2,yy+ch/2,0,xx+cw/2,yy+ch/2,cw*.6);g.addColorStop(0,day?'rgba(60,117,83,'+(.55*v.fraction)+')':'rgba(161,201,175,'+(.55*v.fraction)+')');g.addColorStop(1,'transparent');box(xx,yy,cw-7,ch,g);for(let j=0;j<Math.round(v.fraction*18);j++)dot(xx+10+(j%9)*5,yy+8+Math.floor(j/9)*5,1.5,sel(v))}text(v.value===null?'—':format(v.value),xx+(cw-7)/2,yy+ch/2,25,C.ink,'center','SRNexus');hit(v,xx,yy,cw-7,ch)});return
 }
 if(f==='G'){
  const parent=new Map(model.edges.map(e=>[e.to,e.from])),children=new Map(),by=new Map(m.map(v=>[v.id,v]));for(const e of model.edges){if(!children.has(e.from))children.set(e.from,[]);children.get(e.from).push(e.to)}const order=[];function walk(id,depth){order.push([by.get(id),depth]);for(const child of children.get(id)||[])walk(child,depth+1)}for(const v of m)if(!parent.has(v.id))walk(v.id,0);let pos=new Map();order.forEach(([v,d],i)=>pos.set(v.id,[Math.min(360,80+d*65),52+i*61]));for(const e of model.edges){const [a,b]=pos.get(e.from),[d,g]=pos.get(e.to);line(a,b+10,a,g,C.muted,.9);line(a,g,d-35,g,C.muted,.9)}
  order.forEach(([v,d])=>{let [a,b]=pos.get(v.id);if(d===0)artSphere(x,a,b,22,day);else{const g=x.createLinearGradient(a-36,b,a+36,b);g.addColorStop(0,C.soft);g.addColorStop(.5,sel(v));g.addColorStop(1,C.gray);x.beginPath();x.ellipse(a,b,36,11,0,0,TAU);x.fillStyle=g;x.fill();ell(a,b,36,11,v.id===selected?C.gold:C.line,.8);ell(a,b+6,36,11,C.line,.65)}text(cut(v.label,40),a+48,b-4,13);text(cut(v.id,35),a+48,b+13,10,C.muted,'left','monospace');hit(v,a-38,b-23,w-a+38,48)});return
 }
}
export function mountChart(container,spec,{day=false,scale=1,onRecord=()=>{}}={}){
 const d=container.ownerDocument,model=chartModel(spec),section=elt(d,'section');section.className='plane';section.dataset.family=model.family;
 const tag=elt(d,'div',familyNames[model.family]);tag.className='eyebrow';section.append(tag,elt(d,'h2',spec.caption));
 const wrap=elt(d,'div');wrap.className='chart-wrap';const c=elt(d,'canvas');c.className='chart';c.style.minWidth=(540*scale)+'px';c.style.aspectRatio='760/'+chartHeight(model);c.setAttribute('aria-hidden','true');wrap.append(c);section.append(wrap);
 const note=elt(d,'p',spec.note||'Exact values and source relationships are available below.');note.className='chart-note';section.append(note);
 const details=elt(d,'details'),summary=elt(d,'summary','Exact records and relationships'),tw=elt(d,'div');tw.className='tablewrap';const table=elt(d,'table');const cap=elt(d,'caption',spec.caption);table.append(cap);const h=elt(d,'thead'),tr=elt(d,'tr');for(const k of ['Record','Value']){let th=elt(d,'th',k);th.scope='col';tr.append(th)}h.append(tr);table.append(h);const b=elt(d,'tbody');
 let selected=null;const redraw=()=>paintChart(c,model,{day,selected,scale});function choose(id){selected=id;redraw();onRecord(id,model)}
 for(const v of model.marks){const r=elt(d,'tr'),a=elt(d,'td'),btn=elt(d,'button',v.label);btn.type='button';btn.addEventListener('click',()=>choose(v.id));a.append(btn);r.append(a,elt(d,'td',model.edges?'Relationship record':exactValue(v)));b.append(r)}
 for(const e of model.edges||[]){const r=elt(d,'tr');r.append(elt(d,'td',e.from+' → '+e.to),elt(d,'td',e.kind+' · '+e.evidenceRef));b.append(r)}table.append(b);tw.append(table);details.append(summary,tw);section.append(details);container.append(section);
 c.addEventListener('click',e=>{const p=c.getBoundingClientRect(),[w,h]=c._srLogical||[1,1],a=(e.clientX-p.left)*w/p.width,b=(e.clientY-p.top)*h/p.height;const mark=c._srHits?.find(v=>a>=v.a&&a<=v.a+v.w&&b>=v.b&&b<=v.b+v.h);if(mark)choose(mark.id)});
 const ro=new ResizeObserver(redraw);ro.observe(wrap);redraw();d.fonts.ready.then(()=>{if(c.isConnected)redraw()});return()=>ro.disconnect();
}

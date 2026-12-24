from pathlib import Path
from fontTools.ttLib import TTFont
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.svgLib.path import parse_path
import json,re,base64
R=Path(__file__).resolve().parents[1];O=R/'Sarratum-Punctuation-Study';B=R/'Sarratum-Type-Foundry-v0.5.3/fonts'
bases={p.stem.removeprefix('Sarratum-').removesuffix('-Regular'):p for p in B.glob('*.ttf')}
bases['Manus']=R/'Sarratum-Manus-Inclination-Study/fonts/Sarratum-Manus-Inclined-Study.ttf'
bases['Manus-Calligraphique']=R/'Sarratum-Manus-Brush-Flair-Study/fonts/Sarratum-Manus-Calligraphique-Brush-Flair-Study.ttf'
bases['Regalia-Calligraphique']=R/'Sarratum-Calligraphique-Regal-Z-Study/fonts/Sarratum-Regalia-Calligraphique-Regal-Z-Study.ttf'
def shape(cx,y,size,comma):
 # Clockwise outline with counter-clockwise counter; font units, soft cubic curves.
 x=cx-size/2;w=size;h=size;k=.55228475
 if not comma:
  d=f'M {x+w/2} {y} C {x+w/2-k*w/2} {y} {x} {y+h/2-k*h/2} {x} {y+h/2} C {x} {y+h/2+k*h/2} {x+w/2-k*w/2} {y+h} {x+w/2} {y+h} C {x+w/2+k*w/2} {y+h} {x+w} {y+h/2+k*h/2} {x+w} {y+h/2} C {x+w} {y+h/2-k*h/2} {x+w/2+k*w/2} {y} {x+w/2} {y} Z'
 else:
  d=f'M {x+w/2} {y} C {x+w*.22} {y} {x} {y+h*.22} {x} {y+h*.5} C {x} {y+h*.78} {x+w*.22} {y+h} {x+w*.5} {y+h} C {x+w*.8} {y+h} {x+w} {y+h*.79} {x+w} {y+h*.5} C {x+w} {y-h*.43} {x+w*.63} {y-h*.90} {x-w*.05} {y-h*1.05} C {x+w*.39} {y-h*.82} {x+w*.63} {y-h*.48} {x+w*.71} {y+h*.05} C {x+w*.64} {y+h*.02} {x+w*.57} {y} {x+w*.5} {y} Z'
 # Reverse winding: hollow counter.
 rr=w*.23;mid=cx;cy=y+h/2
 d+=f' M {mid} {cy-rr} C {mid+rr*k} {cy-rr} {mid+rr} {cy-rr*k} {mid+rr} {cy} C {mid+rr} {cy+rr*k} {mid+rr*k} {cy+rr} {mid} {cy+rr} C {mid-rr*k} {cy+rr} {mid-rr} {cy+rr*k} {mid-rr} {cy} C {mid-rr} {cy-rr*k} {mid-rr*k} {cy-rr} {mid} {cy-rr} Z'
 return d
checks=[]
for name,src in bases.items():
 f=TTFont(src,recalcTimestamp=False);glyf=f['glyf'];before=TTFont(src)
 for char in '.,':
  n=f.getBestCmap()[ord(char)];g=glyf[n];g.recalcBounds(glyf);adv,_=f['hmtx'][n]
  if char=='.':size=g.yMax-g.yMin;cx=(g.xMin+g.xMax)/2;y=g.yMin
  else:
   pg=glyf[f.getBestCmap()[ord('.')]];pg.recalcBounds(glyf);size=pg.yMax-pg.yMin;cx=(g.xMin+g.xMax)/2;y=0
  pen=TTGlyphPen(None);parse_path(shape(cx,y,size,char==','),Cu2QuPen(pen,.3));ng=pen.glyph();ng.recalcBounds(None);glyf[n]=ng;f['hmtx'][n]=(adv,ng.xMin)
 for rec in list(f['name'].names):
  if rec.nameID==5:f['name'].setName('Version 0.6.1 punctuation study',5,rec.platformID,rec.platEncID,rec.langID)
 p=O/'fonts'/f'{name}.ttf';f.save(p);w=TTFont(p);w.flavor='woff2';w.save(p.with_suffix('.woff2'))
 f2=TTFont(p);fw=TTFont(p.with_suffix('.woff2'))
 def coords(t,n):
  g=t['glyf'][n];xy,ends,flags=g.getCoordinates(t['glyf']);return list(xy),list(ends),[int(a)&1 for a in flags]
 selected={f.getBestCmap()[ord(c)] for c in '.,'}
 checks.append({'face':name,'unchanged_other_glyphs':all(coords(before,n)==coords(f2,n) and before['hmtx'][n]==f2['hmtx'][n] for n in f2.getGlyphOrder() if n not in selected),'advance_widths_preserved':all(before['hmtx'][n][0]==f2['hmtx'][n][0] for n in selected),'other_layout_tables_preserved':all(before.getTableData(t)==f2.getTableData(t) for t in ('GPOS','GSUB') if t in before),'counter_contours':all(f2['glyf'][n].numberOfContours==2 for n in selected),'woff2_parity':all(coords(f2,n)==coords(fw,n) for n in f2.getGlyphOrder())})
s=(R/'Sarratum-Full-Font-Review-v0.6.html').read_text()
for name in bases:
 data=base64.b64encode((O/'fonts'/f'{name}.woff2').read_bytes()).decode()
 pat=r'(@font-face\{font-family:"'+re.escape(name)+r'";src:url\(data:font/woff2;base64,)[^)]*'
 s,count=re.subn(pat,lambda m:m.group(1)+data,s,count=1);assert count==1,name
s=s.replace('Review edition.</strong>', 'Punctuation review edition.</strong>')
s=s.replace('<h2 id="web">In a webpage</h2>','''<h2 id="punctuation">Punctuation in context</h2><p class="foot">Each line uses the same font shown on the left. Enter your own examples to check readability at the sizes you expect to use.</p>'''+''.join(f'<section class="spec"><div><h3>{name.replace("-"," ")}</h3></div><div style="font:48px/1.8 {name};'+('font-feature-settings: &quot;calt&quot; 1, &quot;ss01&quot; 1;' if name=='Regalia-Calligraphique' else '')+'" contenteditable="true">Hello, Sarratum. 1,000.00 · O o 0<br><span style="font-size:180px;line-height:1.3">, .</span></div></section>' for name in bases)+'''<p class="foot">Hollow punctuation may fill in at small sizes; review on your target screens and browsers before production.</p><h2 id="web">In a webpage</h2>''')
s=s.replace('<a href="#web">Webpage</a>','<a href="#punctuation">Punctuation</a><a href="#web">Webpage</a>')
s=s.replace('Review build: Regalia Calligraphique','Punctuation has been updated in all nine review faces. Review build: Regalia Calligraphique')
(R/'Sarratum-Font-Punctuation-Review.html').write_text(s)
(O/'checks.json').write_text(json.dumps(checks,indent=2))
assert all(all(v for k,v in x.items() if k!='face') for x in checks),checks
print('Verified punctuation-only changes, advances, layout and WOFF2 parity:',len(checks),'faces')

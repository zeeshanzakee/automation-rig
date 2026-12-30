"""Source-bound real-browser capture and structural assurance (not independent acceptance).

Uses existing Sarratum design-language contrast checks. A captured image is a
candidate observation, never an approved golden. No automatic rebaseline.
"""
from __future__ import annotations
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import socket
import subprocess
import tempfile
import threading
import time

import uvicorn
from engine.monitor import create_app
from tools.design.commission import define_language, contrast

CONTRACT_PATH="templates/design/sarratum/observatory.visual-contract.json"

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def git(root,*args):
    return subprocess.check_output(["git","-C",str(root),*args],text=True).strip()

@contextmanager
def serve(root,scope=None):
    sock=socket.socket()
    sock.bind(("127.0.0.1",0));sock.listen()
    port=sock.getsockname()[1]
    server=uvicorn.Server(uvicorn.Config(create_app(root,scope=scope,port=port,enforce_loopback=True),log_level="error",lifespan="off"))
    thread=threading.Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True)
    thread.start()
    try:
        deadline=time.monotonic()+15
        while not server.started and time.monotonic()<deadline:time.sleep(.05)
        if not server.started:raise RuntimeError("browser_server_not_started")
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit=True;thread.join(timeout=5);sock.close()

def capture(page,output,name,screenshots):
    shot=output/name
    page.screenshot(path=str(shot),animations="disabled")
    screenshots[name]=sha(shot)
    return screenshots[name]

def check_observed_contrast(page):
    # Measure actual computed foreground and nearest opaque background. When
    # opacity, gradient or image appears before an opaque layer, don't pretend
    # a token comparison establishes composited contrast: flag it for review.
    samples=page.evaluate("""() => {
      const selector='h1,h2,h3,p,small,span,button,label,input,select,textarea,td,th,dt,dd,a,pre,summary,.metric,.number,.kpi-label,.identity,#timestamp,#mode,#connection';
      const parse=v=>{const m=v.match(/^rgba?\\(([^)]+)\\)$/); if(!m)return null;const a=m[1].split(',').map(Number);return a.length===3?[...a,1]:a};
      const hex=a=>'#'+a.slice(0,3).map(x=>Math.round(x).toString(16).padStart(2,'0')).join('');
      const seen=new Map(),unmeasured=[];
      for(const e of document.querySelectorAll(selector)){
        const cs=getComputedStyle(e),rect=e.getBoundingClientRect();
        if(rect.right<=0||!rect.width||!rect.height||e.disabled||cs.visibility!=='visible'||cs.display==='none')continue;
        if(![...e.childNodes].some(n=>n.nodeType===3&&n.textContent.trim())&&!['INPUT','SELECT','TEXTAREA'].includes(e.tagName))continue;
        const fg=parse(cs.color);if(!fg||fg[3]!==1)continue;
        let bg=null;
        for(let node=e;node;node=node.parentElement){
          const style=getComputedStyle(node),c=parse(style.backgroundColor);
          if(Number(style.opacity)!==1||style.backgroundImage!=='none'){unmeasured.push(e.tagName+':effect');break}
          if(c&&c[3]===1){bg=c;break}
          if(c&&c[3]!==0){unmeasured.push(e.tagName+':alpha');break}
        }
        if(!bg){unmeasured.push(e.tagName+':background');continue}
        const large=parseFloat(cs.fontSize)>=24||(parseFloat(cs.fontSize)>=18.667&&Number(cs.fontWeight)>=700);
        const sample={foreground:hex(fg),background:hex(bg),minimum:large?3:4.5,selector:e.tagName.toLowerCase()};
        seen.set(sample.foreground+sample.background+sample.minimum,sample);
      }
      for(const id of ['workspace','presentation','theme','refresh']){
        const e=document.getElementById(id),cs=getComputedStyle(e),fg=parse(cs.borderTopColor),bg=parse(cs.backgroundColor);
        if(e.disabled)continue;
        if(fg&&bg&&fg[3]===1&&bg[3]===1)seen.set(id+':border',{foreground:hex(fg),background:hex(bg),minimum:3,selector:id+':border'});
        else unmeasured.push(id+':border');
      }
      return {pairs:[...seen.values()],unmeasured:[...new Set(unmeasured)]};
    }""")
    colors=[];pairs=[]
    for i,r in enumerate(samples["pairs"]):
        colors.extend([{"id":f"fg{i}","hex":r["foreground"]},{"id":f"bg{i}","hex":r["background"]}])
        pairs.append({"foreground":f"fg{i}","background":f"bg{i}","minimum":r["minimum"]})
    result=define_language({"colors":colors,"contrast_pairs":pairs})
    assert result["valid"],("computed_contrast",samples,result)
    # The intended essential surfaces are opaque. Report not-measured roles
    # separately, not as a passing WCAG verdict.
    assert not samples["unmeasured"],("unsupported_composite",samples["unmeasured"])
    return {"actual_pairs":samples["pairs"],"checks":result["checks"],"unmeasured":samples["unmeasured"]}

def bounds(page,contract):
    rows=page.evaluate("""ids=>ids.map(id=>{
      const e=document.getElementById(id);if(!e)return {id,missing:true};
      const r=e.getBoundingClientRect(),s=getComputedStyle(e);
      const focusables=[...document.querySelectorAll('a[href],button:not(:disabled),input:not(:disabled),select:not(:disabled),textarea:not(:disabled),[tabindex="0"]')].filter(x=>x.getClientRects().length);
      return {id,focus_order:Math.max(0,focusables.indexOf(e)+1),rect:[r.x,r.y,r.width,r.height],styles:{fontFamily:s.fontFamily,fontSize:s.fontSize,color:s.color,backgroundColor:s.backgroundColor},visible:!!(r.width&&r.height)};
    })""",contract["required_elements"])
    assert all(not r.get("missing") and r["visible"] for r in rows),rows
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1"),"unexpected_whole_page_overflow"
    return rows

def font_faces(page,contract):
    faces=page.evaluate("""async c=>{
      const result={};
      for(const name of c.required_fonts){
        const loaded=await document.fonts.load('16px "'+name+'"',c.font_probes.text);
        result[name]=loaded.length>0&&loaded.every(f=>f.status==='loaded');
      }
      await document.fonts.ready;return result
    }""",contract)
    assert all(faces.values()),faces
    return faces

def font_probe(page,contract,output,screenshots,theme):
    # Render exact approved glyphs at real CSS sizes. Evidence captures for
    # manual legibility/shaping review, not a claim the counters are readable.
    page.evaluate("""c=>{
      const box=document.createElement('section');box.id='font-probe';
      box.style.cssText='background:var(--panel);color:var(--ink);padding:20px;position:relative;width:100%;';
      for(const name of c.required_fonts){
        const row=document.createElement('div');row.style.cssText='display:flex;align-items:center;flex-wrap:wrap;gap:12px;margin-bottom:10px';
        const label=document.createElement('span');label.textContent=name;row.append(label);
        for(const size of c.font_probes.sizes_px){
          const span=document.createElement('span');span.style.fontFamily='"'+name+'"';span.style.fontSize=size+'px';span.textContent=c.font_probes.text;row.append(span)
        }box.append(row)
      }
      const z=document.createElement('div');z.id='regal-probe';z.textContent='Z';z.style.cssText='display:grid;place-items:center;width:160px;height:92px;font:48px "Sarratum Regalia Calligraphique";font-feature-settings:"calt" 1,"ss01" 0;background:var(--panel);color:var(--ink)';box.append(z);
      document.getElementById('content').append(box)
    }""",contract)
    page.locator("#font-probe").screenshot(path=str(output/f"font-probe-{theme}.png"),animations="disabled")
    name=f"font-probe-{theme}.png";screenshots[name]=sha(output/name)
    z=page.locator("#regal-probe")
    before=z.screenshot(animations="disabled")
    page.evaluate("""document.getElementById('regal-probe').style.fontFeatureSettings='"calt" 1,"ss01" 1'""")
    after=z.screenshot(animations="disabled")
    assert before!=after,"Regal Z feature produced no observable image difference"
    for name,blob in [(f"regal-Z-default-{theme}.png",before),(f"regal-Z-ss01-{theme}.png",after)]:
        (output/name).write_bytes(blob);screenshots[name]=sha(output/name)
    page.evaluate("document.getElementById('font-probe').remove()")

def check_focus(page):
    page.keyboard.press("Tab")
    focus=page.evaluate("""()=>{
      const e=document.activeElement,s=getComputedStyle(e);
      return {tag:e.tagName,outline:s.outlineStyle,width:parseFloat(s.outlineWidth),color:s.outlineColor};
    }""")
    assert focus["tag"] in {"A","BUTTON","SELECT","INPUT"} and focus["outline"]!="none" and focus["width"]>=2,focus
    # Actual computed outline against actual opaque control plane.
    focus_color=page.evaluate("getComputedStyle(document.activeElement).outlineColor")
    panel=page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--panel').trim()")
    match=re.fullmatch(r"rgb\((\d+),\s*(\d+),\s*(\d+)\)",focus_color)
    assert match and contrast("#"+"".join(f"{int(x):02x}" for x in match.groups()),panel)>=3
    page.keyboard.press("Tab")
    return focus

def verify(root,output):
    from playwright.sync_api import sync_playwright
    contract=json.loads((root/CONTRACT_PATH).read_text(encoding="utf-8"))
    output.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="rig-di-browser-") as state:
        old=os.environ.get("AUTOMATION_RIG_STATE_DIR")
        os.environ["AUTOMATION_RIG_STATE_DIR"]=state
        try:
            with serve(root) as url, sync_playwright() as p:
                browser=p.chromium.launch(channel="chrome")
                screenshots={};measurements=[];errors=[];capture_context={}
                version=browser.version
                for viewport in contract["required_viewports"]:
                    width,height=viewport["width"],viewport["height"]
                    for theme in contract["themes"]:
                        page=browser.new_page(viewport=viewport,device_scale_factor=contract["device_scale_factor"],
                                              reduced_motion=contract["reduced_motion"],locale=contract["locale"])
                        page.on("pageerror",lambda err:errors.append(str(err)))
                        page.goto(url+"/intelligence?classic=1&theme="+theme,wait_until="domcontentloaded")
                        page.get_by_text("Leaf tasks",exact=True).wait_for()
                        faces=font_faces(page,contract)
                        ready=page.evaluate("performance.now()")
                        timing=page.evaluate("""()=>({navigation:performance.getEntriesByType('navigation')[0]?.duration,resources:performance.getEntriesByType('resource').length})""")
                        focus=check_focus(page)
                        projection=page.locator("#panels .metric").all_text_contents()
                        scope=page.locator("#workspace").input_value()
                        for mode in contract["modes"]:
                            page.locator("#presentation").select_option(mode)
                            assert page.evaluate("document.documentElement.dataset.presentation")==mode
                            assert page.locator("#panels .metric").all_text_contents()==projection and page.locator("#workspace").input_value()==scope
                            observed=bounds(page,contract);checks=check_observed_contrast(page)
                            assert page.evaluate("getComputedStyle(document.documentElement).scrollBehavior")== "auto"
                            checksum=capture(page,output,f"overview-{width}-{theme}-{mode}.png",screenshots)
                            capture_context[f"overview-{width}-{theme}-{mode}.png"]={"viewport":viewport,"theme":theme,"mode":mode,"font_faces":faces,"device_scale_factor":contract["device_scale_factor"],"reduced_motion":"reduce"}
                            measurements.append({"viewport":viewport,"theme":theme,"mode":mode,"device_scale_factor":contract["device_scale_factor"],
                                                 "locale":contract["locale"],"reduced_motion":contract["reduced_motion"],"font_faces":faces,"observed":observed,
                                                 "contrast":checks,"focus":focus,"screenshot_sha256":checksum,
                                                 "lab_snapshot_ready_ms":round(ready,2),"lab_navigation":timing})
                        if width==1440:
                            # All major views and detailed keyboard/scope paths on the real data.
                            page.locator("#presentation").select_option("contemplative")
                            for view in ["delivery","requirements","capabilities","quality","operations","usage","governance","analytics","control"]:
                                page.locator(f'button[data-view="{view}"]').click()
                                page.locator("#panels .panel").first.wait_for()
                                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1"),view+" overflow"
                                check_observed_contrast(page)
                            disabled=page.get_by_text("Controls disabled.",exact=False)
                            disabled.wait_for(state="visible")
                            assert disabled.count()==1 and page.locator("#owner-token").count()==0
                            page.locator('button[data-view="delivery"]').click()
                            record=page.locator("#panels table tbody button.record").first
                            if record.count():
                                record.click();assert page.locator("#detail").is_visible()
                                assert "record=" in page.url
                                page.keyboard.press("Escape");assert not page.locator("#detail").is_visible()
                            font_probe(page,contract,output,screenshots,theme)
                            # CSS zoom is a reproducible lab proxy, not native browser zoom or manual assessment.
                            page.evaluate("document.documentElement.style.zoom='2';window.scrollTo(0,0)")
                            assert page.locator("#view-title").is_visible()
                            capture(page,output,f"css-zoom-200-{theme}.png",screenshots)
                            for name in [f"font-probe-{theme}.png",f"regal-Z-default-{theme}.png",f"regal-Z-ss01-{theme}.png",f"css-zoom-200-{theme}.png"]:
                                capture_context[name]={"viewport":viewport,"theme":theme,"mode":"contemplative","font_faces":faces,"device_scale_factor":1,"reduced_motion":"reduce","css_zoom":2 if name.startswith("css-zoom") else 1}
                        page.close()
                # Font failure and SSE disruption use actual network failures,
                # then confirm snapshot fallback and truthful stale status.
                page=browser.new_page(viewport={"width":390,"height":844},reduced_motion="reduce",locale=contract["locale"])
                page.route("**/*.woff2",lambda route:route.abort())
                page.route("**/api/events",lambda route:route.abort())
                page.goto(url+"/intelligence?classic=1",wait_until="domcontentloaded")
                page.get_by_text("Leaf tasks",exact=True).wait_for()
                page.locator('#connection[data-state="disconnected"]').wait_for()
                assert page.locator("#presentation").is_enabled()
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
                failed_faces=page.evaluate("""async()=>{await document.fonts.ready;return Object.fromEntries([...document.fonts].map(f=>[f.family,f.status]))}""")
                assert any("Ratio" in k and v=="error" for k,v in failed_faces.items()),failed_faces
                fallback_context={"viewport":{"width":390,"height":844},"theme":"nocturnal","mode":"contemplative","font_faces":failed_faces,"device_scale_factor":1,"reduced_motion":"reduce"}
                capture(page,output,"font-failure-disconnected.png",screenshots)
                capture_context["font-failure-disconnected.png"]=fallback_context
                page.route("**/api/intelligence*",lambda route:route.abort())
                page.locator("#refresh").click()
                page.get_by_text("Last displayed records may be stale.",exact=False).wait_for()
                capture(page,output,"stale-snapshot.png",screenshots)
                capture_context["stale-snapshot.png"]=fallback_context
                page.close()
                with serve(root,scope="rig-build") as scoped:
                    page=browser.new_page(viewport={"width":390,"height":844},reduced_motion="reduce")
                    page.goto(scoped+"/intelligence?classic=1",wait_until="domcontentloaded")
                    page.get_by_text("Leaf tasks",exact=True).wait_for()
                    assert not page.locator('button[data-view="usage"]').is_visible()
                    assert not page.locator('button[data-view="control"]').is_visible()
                    assert page.request.get(scoped+"/api/observability").status==404
                    scoped_faces=font_faces(page,contract)
                    capture(page,output,"rig-build-scoped.png",screenshots)
                    capture_context["rig-build-scoped.png"]={"viewport":{"width":390,"height":844},"theme":"nocturnal","mode":"contemplative","font_faces":scoped_faces,"device_scale_factor":1,"reduced_motion":"reduce"}
                    page.close()
                browser.close()
                assert not errors,errors
            assets=[CONTRACT_PATH,"templates/design/sarratum/Sarratum-Design-Language-v1.0.md","templates/design/sarratum/sarratum.tokens.json",
                    "monitoring/frontend/observatory.css","monitoring/frontend/observatory.js","monitoring/frontend/index.html","monitoring/frontend/sarratum/MANIFEST.sha256"]
            result={"status":"passed","browser":"chrome","browser_version":version,"platform":platform.platform(),
                    "viewports":[v["width"] for v in contract["required_viewports"]],"screenshots":screenshots,
                    "source_sha":git(root,"rev-parse","HEAD"),"tree_sha":git(root,"rev-parse","HEAD^{tree}"),
                    "asset_sha256":{name:sha(root/name) for name in assets},"measurements":measurements,"capture_context":capture_context,
                    "checks":["computed_contrast","keyboard_focus","responsive_reflow","reduced_motion","two_modes_same_projection",
                              "nine_fonts_loaded","regal_z_render_difference","font_failure","stale_snapshot","scope_isolation"],
                    "independent_visual_baseline":"pending","wcag_conformance":"not_claimed","manual_pending":contract["manual_pending"],
                    "provider_invocations":0}
            (output/"browser-proof.json").write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")
            print(json.dumps({k:v for k,v in result.items() if k!="measurements"}))
        finally:
            if old is None:os.environ.pop("AUTOMATION_RIG_STATE_DIR",None)
            else:os.environ["AUTOMATION_RIG_STATE_DIR"]=old

def main():
    parser=argparse.ArgumentParser();parser.add_argument("--output",type=Path,required=True)
    a=parser.parse_args();verify(Path.cwd(),a.output)
if __name__=="__main__":main()

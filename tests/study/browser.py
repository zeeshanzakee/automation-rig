import os
from playwright.sync_api import sync_playwright
from engine.monitor import create_app
from fastapi.testclient import TestClient
from pathlib import Path
with sync_playwright() as p:
 b=p.chromium.launch(executable_path=os.environ.get('RIG_CHROMIUM'),headless=True)
 for scope in (None,'rig-build'):
  client=TestClient(create_app(Path.cwd(),scope))
  page=b.new_page(viewport={'width':1280,'height':900})
  errors=[];urls=[]
  page.on('pageerror',lambda e:errors.append(str(e)))
  def serve(route):
   url=route.request.url
   urls.append(url)
   if not url.startswith("http://rig.local/") or 'stream' in url or 'events' in url:return route.abort()
   r=client.get(url.split('rig.local')[1])
   route.fulfill(status=r.status_code,body=r.content,headers={k:v for k,v in r.headers.items() if k in ('content-type','content-security-policy')})
  page.route('**/*',serve)
  page.goto('http://rig.local/intelligence')
  page.wait_for_selector('[data-family="D"]',timeout=15000)
  for view in ('overview','delivery','requirements','quality','operations','analytics','governance','capabilities','usage','control'):
   btn=page.locator('[data-view="'+view+'"]')
   if scope and view in ("usage","control"):
    assert not btn.is_visible();continue
   assert btn.is_visible()
   btn.click(timeout=3000);page.wait_for_timeout(300)
   print(scope,view,page.locator('.study-chart').evaluate_all('(nodes)=>nodes.map(n=>n.dataset.family)'),page.locator('#panels').inner_text()[:48],flush=True)
   expected={"overview":"D","delivery":"BC","requirements":"G","quality":"A","governance":"H","analytics":"F"}.get(view,"")
   for family in expected: page.wait_for_selector('[data-family="'+family+'"]',timeout=5000)
  if scope is None:
   assert page.evaluate("""async()=>{const m=await import('/assets/study/surfaces.mjs');const div=document.createElement('div');m.paint(div,'usage',[],[{day_utc:'2026-12-01',overall:{attempts:3}},{day_utc:'2026-12-02',overall:{attempts:0}}]);return div.querySelectorAll('[data-family=E] circle').length}""")==2
  page.locator('[data-view=overview]').click()
  page.select_option('#theme','luminous')
  page.select_option('#presentation','operational')
  page.check('#still')
  page.set_viewport_size(dict(width=390,height=844));page.wait_for_timeout(200)
  print('overflow',page.evaluate('document.documentElement.scrollWidth-innerWidth'),'errors',errors,flush=True)
  assert not errors and page.evaluate("document.documentElement.scrollWidth<=innerWidth")
  assert all(u.startswith("http://rig.local/") for u in urls)
  if scope:assert not any('/api/observability' in url for url in urls)
  page.close()
 b.close()

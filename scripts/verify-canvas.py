"""Run against an isolated loopback monitor. No control token or provider required."""
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from engine.dashboard_browser import serve
from playwright.sync_api import sync_playwright, expect


def matrix(page, captures):
    nav=page.locator(".sr nav button")
    count=0
    broken=[]
    for theme in ("nocturnal","luminous"):
        page.select_option("[data-focus=theme]",theme)
        for mode in ("living","inspector","contemplative"):
            page.select_option("[data-focus=mode]",mode)
            for scale in ("100","200"):
                page.select_option("[data-focus=scale]",scale)
                for index in range(11):
                    nav.nth(index).click()
                    for width,height in ((1920,1080),(1440,900),(768,1024),(390,844),(320,740)):
                        page.set_viewport_size(dict(width=width,height=height))
                        overflow=page.evaluate("document.documentElement.scrollWidth-innerWidth")
                        if overflow>1:
                            print(theme,mode,scale,index,width,overflow,flush=True)
                            broken.append((mode,index,width,overflow))
                        count+=1
                    if index in (0,10) and mode=="living":
                        page.screenshot(path=str(captures/f"{index}-{theme}-{scale}-320.png"))
                print(theme,mode,scale,count,flush=True)
    assert count==660 and not broken, broken[:10]


def check():
    captures = Path(tempfile.mkdtemp(prefix="rig-canvas-"))
    errors = []
    with serve(ROOT) as url, sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
        page = browser.new_page(viewport={"width":1440,"height":900})
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("response", lambda response: errors.append(response.url) if response.status>=400 else None)
        page.set_default_timeout(8000)
        page.goto(url+"/intelligence")
        nav = page.locator(".sr nav button")
        nav.first.wait_for(timeout=45000)
        assert nav.count() == 11, nav.count()
        for index in range(11):
            nav.nth(index).click()
            page.evaluate("document.fonts.ready")
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
            page.screenshot(path=str(captures/f"view-{index}.png"))
        faces=page.evaluate("""async () => {
          const faces=[...document.fonts].filter(f=>f.family.startsWith('SR'));
          await Promise.all(faces.map(f=>f.load()));
          return faces.filter(f=>f.status==='loaded').length
        }""")
        assert faces==4, faces
        # Only simulate the UI capability flag. No token, messages or control POSTs.
        page.route("**/api/control/config",lambda route:route.fulfill(
            json={"enabled":True,"operations":["chat-preview"]}))
        page.goto(url+"/intelligence?view=conversation")
        nav.last.wait_for(timeout=45000)
        nav.last.click()
        message=page.locator("#chat-message")
        message.wait_for()
        assert page.locator(".chat-log").bounding_box()["height"]>100
        page.screenshot(path=str(captures/"chat.png"),full_page=True)
        message.evaluate("e=>{e.value='local draft';e.disabled=false;e.focus()}")
        page.evaluate("async()=>{canvasSignature='';await load()}")
        assert message.input_value()=="local draft" and message.evaluate("e=>document.activeElement===e")
        page.select_option("[data-focus=scope]", "rig-build")
        expect(nav).to_have_count(8, timeout=15000)
        assert not page.locator('[data-focus=nav-usage], [data-focus=nav-owner], #chat-message').count()
        page.select_option("[data-focus=scope]", "@operations")
        expect(nav).to_have_count(11, timeout=15000)
        if "--matrix" in sys.argv:
            matrix(page,captures)
        page.goto(url+"/intelligence?classic=1")
        assert not page.locator("#living").count()
        browser.close()
    assert not errors, errors
    print("Browser smoke passed. Private captures for visual review in",captures)


if __name__ == "__main__":
    check()

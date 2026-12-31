"""Disposable local equipment browser trial. No live workspace, owner key or provider."""
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import tempfile
import threading
import time

import uvicorn
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from engine import local_blueprint, local_domain, local_records
from engine.retained_continuation import require

IDEA = "Build an Equipment Desk app. Schedule equipment reservations. Use midnight. Print a Booking slip."


def visual_capture(page, browser, folder):
    """Capture four functional elements in the fixed, empty, disposable booking agenda."""
    import base64
    import hashlib
    import platform
    import zlib
    from engine.visual_brief import ROOT, contract, digest, evaluate

    data = json.loads((ROOT / "docs/visual-brief-example.json").read_bytes())
    c = contract(**data)
    # This capture uses a supplied test package and the renderer bytes loaded by this process.
    sources = {file: hashlib.sha256((ROOT / file).read_bytes()).hexdigest()
               for file in ("engine/local_records.py", "engine/local_schedule.py", "engine/local_domain.py",
                            "engine/local_blueprint.py", "scripts/verify-equipment.py")}
    data["source_sha256"] = digest({"idea": IDEA, "files": sources})
    page.set_viewport_size({"width": 1280, "height": 1800})
    page.emulate_media(reduced_motion="reduce")
    page.evaluate("document.fonts.ready")
    selectors = {"view": ".day button", "equipment": ".reserve [name=equipment]",
                 "borrower": ".reserve [name=borrower]", "reserve": ".reserve button"}
    for item in data["visual"]["elements"]:
        expect(page.get_by_role(item["role"], name=item["name"], exact=True)).to_be_visible()
    shot = page.screenshot(animations="disabled")
    # Use the same Chromium decoder. All screenshot pixels remain inside the test process.
    encoded = page.evaluate("""
    async png => {
      const bytes=Uint8Array.from(atob(png), c=>c.charCodeAt(0));
      const img=await createImageBitmap(new Blob([bytes],{type:'image/png'}));
      const ctx=new OffscreenCanvas(img.width,img.height).getContext('2d');
      ctx.drawImage(img,0,0);
      const rgba=ctx.getImageData(0,0,img.width,img.height).data;
      const rgb=new Uint8Array(img.width*img.height*3);
      for(let i=0,j=0;i<rgba.length;i+=4){rgb[j++]=rgba[i];rgb[j++]=rgba[i+1];rgb[j++]=rgba[i+2]}
      const pieces=[];
      for(let i=0;i<rgb.length;i+=32768)pieces.push(String.fromCharCode(...rgb.subarray(i,i+32768)));
      return btoa(pieces.join(''));
    }""", base64.b64encode(shot).decode())
    measured = {}
    for _ in range(48):
        page.keyboard.press("Tab")
        row = page.evaluate("""
        selectors=>{
          const e=document.activeElement;
          const id=Object.keys(selectors).find(k=>e.matches(selectors[k]));
          if(!id)return null;
          const b=e.getBoundingClientRect(),s=getComputedStyle(e);
          const hex=c=>{
            const channels=c.match(/[0-9.]+/g);
            if(channels.length!==3)throw Error("Opaque solid colour required");
            return '#'+channels.map(x=>Number(x).toString(16).padStart(2,'0')).join('');
          };
          return {id,rect:[b.left,b.top,b.width,b.height].map(Math.round),
                  role:e.tagName==='INPUT'?'textbox':'button',
                  name:(e.labels?.[0]?.textContent||e.innerText).trim(),
                  visible:s.visibility==='visible'&&s.display!=='none'&&b.width>0&&b.height>0,
                  focus_visible:e.matches(':focus-visible')&&s.outlineStyle!=='none'&&parseFloat(s.outlineWidth)>0,
                  styles:{color:hex(s.color),background:hex(s.backgroundColor),
                          font_family:s.fontFamily,font_size:s.fontSize,font_weight:s.fontWeight}};
        }""", selectors)
        if row and row["id"] not in measured:
            measured[row["id"]] = dict(row, focus_order=len(measured)+1)
        if len(measured) == len(selectors):
            break
    fonts = page.evaluate("""
      () => {const ctx=document.createElement('canvas').getContext('2d');
        return ['system-ui','sans-serif','serif','monospace'].map(font=>{
            ctx.font='17px '+font;return [font,ctx.measureText('Reserve Desk 012345').width]})}
    """)
    env = dict(platform=platform.platform(), browser="chromium", version=browser.version,
               locale=page.evaluate("navigator.language"), width=1280, height=1800,
               fonts_sha256=digest(fonts), scale=page.evaluate("devicePixelRatio"), motion="reduced")
    data["observed"] = dict(environment=env, source_sha256=data["source_sha256"],
                            contract_sha256=digest(c), elements=list(measured.values()),
                            page_width=page.evaluate("document.documentElement.scrollWidth"),
                            rgb_zlib=base64.b64encode(zlib.compress(base64.b64decode(encoded))).decode())
    report = evaluate(data)
    folder.mkdir(mode=0o700)
    for name, content in [("agenda.png", shot), ("observation.json", json.dumps(data).encode()),
                          ("visual-report.json", json.dumps(report, indent=2).encode()),
                          ("sources.json", json.dumps(sources, indent=2).encode())]:
        with (folder/name).open("xb") as out:
            out.write(content)
    print(json.dumps({k: report[k] for k in ("status", "issues", "golden_status", "rgb_sha256")}))
    page.reload()


def browser_trial(host, password, visual=None):
    with sync_playwright() as browser_api:
        browser = browser_api.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"))
        try:
            page = browser.new_page(http_credentials=dict(username="owner", password=password))
            page.set_default_timeout(10000)
            agenda = host + "/?day=2026-12-30"
            page.goto(agenda)
            expect(page.locator("section")).to_contain_text("No reservations")
            if visual is not None:
                visual_capture(page, browser, visual)
            for width in (1440, 768, 390, 320):
                page.set_viewport_size(dict(width=width, height=800))
                require(page.evaluate("document.documentElement.scrollWidth<=innerWidth+1"),
                        "agenda_overflow_" + str(width))

            def reserve(asset):
                for key, value in dict(equipment=asset, borrower="Lee", start="10:00", end="11:00").items():
                    page.locator(f'.reserve [name="{key}"]').fill(value)
                with page.expect_response(host + "/save") as result:
                    page.get_by_role("button", name="Reserve", exact=True).click()
                return result.value.status

            require(reserve("KIT-1") == 303, "reservation_failed")
            page.wait_for_url(host + "/record/1")
            expect(page.locator("h1")).to_have_text("Booking slip")
            expect(page.locator(".sheet")).to_contain_text("KIT-1")
            require(page.pdf().startswith(b"%PDF-"), "print_failed")
            page.get_by_role("link", name="Day agenda").click()
            expect(page.locator("article")).to_have_count(1)
            expect(page.locator("article")).to_contain_text("10:00 – 11:00")
            require(reserve("kit-1") == 409, "overlap_accepted")
            page.goto(agenda)
            expect(page.locator("article")).to_have_count(1)
        finally:
            browser.close()


def check(visual=None):
    package = dict(workspace="fixture-desk", **local_blueprint.compile_spec(local_domain.interpret(IDEA), {}, "fixture"))
    with tempfile.TemporaryDirectory() as tmp, socket.socket() as sock:
        db = Path(tmp).resolve() / "private" / "test.db"
        revision = local_records.activate(db, [0, None], package, "test", lambda: True)["revision"]
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        password = secrets.token_urlsafe(32)
        app = local_records.server(db, port, password, package["workspace"])
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, proxy_headers=False,
                                               access_log=False, log_level="warning"))
        worker = threading.Thread(target=server.run, kwargs=dict(sockets=[sock]), daemon=True)
        worker.start()
        try:
            for _ in range(200):
                if server.started or not worker.is_alive():
                    break
                time.sleep(.05)
            require(server.started, "fixture_start_failed")
            browser_trial(f"http://127.0.0.1:{port}", password, visual)
        finally:
            server.should_exit = True
            worker.join(timeout=5)
            require(not worker.is_alive(), "fixture_shutdown_failed")
        with local_records.database(db) as conn:
            local_records.health(conn, revision)
            require(conn.execute("SELECT count(*) FROM entries").fetchone() == (1,), "incorrect_booking_count")
        print(json.dumps(dict(fixture="equipment-v1", revision=revision, widths=[1440, 768, 390, 320],
                              reservations=1, overlap_status=409, pdf_generated=True, provider_invocations=0)))


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--visual", type=Path, help="Create a new private directory for an unapproved visual capture")
    check(parser.parse_args().visual)

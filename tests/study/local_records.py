"""Real loopback test with a disposable data store. Run with PYTHONPATH=."""
from contextlib import contextmanager
import os
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
import threading
import time

from playwright.sync_api import sync_playwright
import uvicorn
from engine import local_records as r


@contextmanager
def start(path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
        server=uvicorn.Server(uvicorn.Config(r.server(path,port,"sample","ledger"),log_level="error",
                                           proxy_headers=False,access_log=False))
        thread=threading.Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(.025)
            assert server.started
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit=True
            thread.join(5)
            assert not thread.is_alive()


with TemporaryDirectory() as folder,sync_playwright() as pw:
    path=Path(folder).resolve()/"private"/"db"
    package=dict(workspace="ledger",app=dict(title="Ledger",print_title="Receipt",theme="bronze",order=["name","cost"],fields={
        "name":dict(kind="text",label="Name",required=True),
        "cost":dict(kind="money",label="Cost",required=True)}))
    package["app"]["rules"]=dict(positive=["cost"],unique=["name"],aliases={},defaults={},
        calculations=[dict(key="double",label="Two items",op="+",left="cost",right="cost")])
    r.activate(path,[0,None],package,"test",lambda:True)
    browser=pw.chromium.launch(executable_path=os.getenv("RIG_CHROMIUM"),channel=os.getenv("RIG_BROWSER_CHANNEL"),headless=True)
    for run in range(2):
        with start(path) as host:
            page=browser.new_page(http_credentials=dict(username="owner",password="sample"),
                                  viewport={"width":375,"height":720})
            page.goto(host)
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            if not run:
                page.keyboard.press("Tab")
                assert page.locator("input:focus").count()==1
                page.fill('[name="name"]',"Alex <A>")
                page.fill('[name="cost"]',"14.5")
                page.click("button")
            else:
                page.click('a[href="/record/1"]')
            page.wait_for_url("**/record/1",timeout=3000)
            info=page.request.get(host+"/api/records/1").json()
            assert info["values"]=={"name":"Alex <A>","cost":"14.50","double":"29.00"}
            assert page.request.get(host+"/api/schema").json()["revision"]==info["revision"]
            assert page.locator("h1").inner_text()=="Receipt"
            page.emulate_media(media="print")
            assert page.locator("nav").is_hidden()
            text=page.locator(".sheet").inner_text()
            assert "Alex <A>" in text and "14.50" in text
            assert page.pdf(format="A4").startswith(b"%PDF-")
            page.emulate_media(media="screen")
            assert "29.00" in text
            assert page.request.get(host+"/api/records").json()["items"][0]["values"]==info["values"]
            page.goto(host)
            page.fill('[name="name"]',"Alex <A>")
            page.fill('[name="cost"]',"15")
            with page.expect_response(host+"/save") as response:
                page.click("button")
            assert response.value.status==409
            assert len(page.request.get(host+"/api/records").json()["items"])==1
            page.close()
    browser.close()
print("Record saved, reloaded over loopback after restart and printed to PDF")

"""Real scoped HTTP/SSE smoke test. No operator state, provider or browser mocks."""
import json
import os
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep

import uvicorn
from playwright.sync_api import sync_playwright, expect

from engine.foundation import emit
from engine.monitor import create_app


def exercise(folder):
    root = folder/"rig"
    os.environ["AUTOMATION_RIG_STATE_DIR"] = str(folder/"private")
    for name, port in (("alpha", 9001), ("beta", 9002)):
        workspace = root/"projects"/name
        (workspace/"requirements").mkdir(parents=True)
        (workspace/"project.json").write_text(json.dumps(
            dict(id=name, name=name, type="project", port=port)))
        (workspace/"backlog.json").write_text(json.dumps(
            {"items":[dict(id="PRJ-001", title="First", status="proposed")]}))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = "http://127.0.0.1:"+str(sock.getsockname()[1])
        server = uvicorn.Server(uvicorn.Config(create_app(root, scope="alpha"),
            log_level="error", timeout_graceful_shutdown=4))
        worker = Thread(target=server.run, kwargs={"sockets":[sock]}, daemon=True)
        worker.start()
        try:
            end = monotonic()+10
            while not server.started and monotonic()<end:
                sleep(.05)
            assert server.started
            with sync_playwright() as runtime:
                browser = runtime.chromium.launch(executable_path=os.getenv("RIG_CHROMIUM"))
                page = browser.new_page()
                errors, requests = [], []
                page.on("pageerror",lambda exc:errors.append(str(exc)))
                page.on("request",lambda req:requests.append(req.url))
                page.goto(origin+"/intelligence?view=delivery")
                expect(page.locator("#panels")).to_contain_text("David · next actions")
                expect(page.locator("#event-time")).to_contain_text("sequence")
                page.evaluate("""() => { window.seenProjects=[]; const s=new EventSource("/api/events"); window.probe=s; s.addEventListener("backlog.updated",e=>window.seenProjects.push(JSON.parse(e.data).project_id)); }""")
                page.wait_for_function("window.probe.readyState === 1")
                page.fill("#query","PRJ")
                page.evaluate("window.liveMarker = 123")
                hidden = emit(root,"beta","backlog.updated",{})
                backlog = root/"projects/alpha/backlog.json"
                backlog.write_text(json.dumps({"items":[dict(id="PRJ-002",title="Second",status="proposed")]}))
                update = emit(root,"alpha","backlog.updated",{})
                expect(page.locator("#event-time")).to_contain_text("sequence "+str(update["sequence"]))
                expect(page.locator("#panels")).to_contain_text("PRJ-002")
                expect(page.locator("#panels")).not_to_contain_text("PRJ-001")
                assert page.evaluate("window.liveMarker") == 123 and page.input_value("#query")=="PRJ"
                assert not errors and all(url.startswith(origin+"/") for url in requests)
                assert all("/api/observability" not in url for url in requests)
                assert hidden["sequence"] < update["sequence"]
                page.wait_for_function("window.seenProjects.length > 0")
                assert page.evaluate("window.seenProjects") == ["alpha"]
                browser.close()
        finally:
            server.should_exit=True
            worker.join(8)
            assert not worker.is_alive()


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        exercise(Path(temp).resolve())
    print("Live scoped dashboard refreshed without navigation")

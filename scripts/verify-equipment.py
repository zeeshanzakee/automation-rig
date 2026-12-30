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


def browser_trial(host, password):
    with sync_playwright() as browser_api:
        browser = browser_api.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"))
        try:
            page = browser.new_page(http_credentials=dict(username="owner", password=password))
            page.set_default_timeout(10000)
            agenda = host + "/?day=2026-12-30"
            page.goto(agenda)
            expect(page.locator("section")).to_contain_text("No reservations")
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


def check():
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
            browser_trial(f"http://127.0.0.1:{port}", password)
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
    check()

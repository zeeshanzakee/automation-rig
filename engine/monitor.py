"""Read-only monitoring snapshots and bounded, resumable SSE event replay."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, StreamingResponse, FileResponse, JSONResponse

from engine.events import event_watermark, read_event_page, read_recent_events
from engine.foundation import ROOT, check, discover, read


def canvas_shell(html):
    import re
    html=re.sub(r'<link rel="stylesheet" href="/assets/[^"]+">', '', html)
    return (html.replace('<html lang="en" class="sarratum">','<html lang="en">')
            .replace('</head>', '<link rel="stylesheet" href="/assets/canvas/sarratum.css">'
                     '<link rel="stylesheet" href="/assets/canvas/native.css"></head>')
            .replace('<body>', '<body><main id="living">Loading delivery intelligence…</main>'
                     '<div id="legacy" hidden>')
            .replace('</body>', '</div></body>'))


def _snapshot(root: Path, scope: str | None, valid: dict, watermark: int) -> dict[str, Any]:
    rows = []
    for path, manifest in discover(root):
        if scope is not None and manifest["id"] != scope:
            continue
        data = {}
        errors = []
        for file in [path / "backlog.json", *sorted((path / "requirements").glob("*.json"))]:
            key = file.relative_to(path).as_posix()
            cache = (manifest["id"], key)
            try:
                if file.is_symlink() or file.parent.is_symlink():
                    raise ValueError("symlink_not_allowed")
                value = check("backlog" if key == "backlog.json" else "requirements", read(file))
                valid[cache] = value
            except Exception:
                errors.append(key + " invalid or unreadable")
                value = valid.get(cache, {"items": []})
            data[key] = {
                "items": [
                    {field: item[field] for field in ("id", "title", "status") if field in item}
                    for item in value["items"]
                ]
            }
        rows.append({"manifest": manifest, "artefacts": data, "warnings": errors})
    return {
        "projects": rows,
        "events": read_recent_events(root, scope=scope, limit=50, through=watermark),
        "watermark": watermark,
    }


def _parse_cursor(value: str | None) -> int | None:
    if value is None:
        return None
    if not value.isascii() or not value.isdecimal():
        raise ValueError("invalid_event_cursor")
    cursor = int(value)
    if cursor < 0:
        raise ValueError("invalid_event_cursor")
    return cursor


def _sse(event: str, data: object, event_id: int | None = None) -> str:
    prefix = f"id: {event_id}\n" if event_id is not None else ""
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return f"{prefix}event: {event}\ndata: {raw}\n\n"


async def _event_stream(
    request: Request,
    root: Path,
    scope: str | None,
    valid: dict,
    *,
    page_limit: int = 50,
    poll_interval: float = 1.0,
    heartbeat_seconds: float = 15.0,
) -> AsyncIterator[str]:
    try:
        cursor = _parse_cursor(request.headers.get("last-event-id"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid Last-Event-ID") from exc

    if cursor is None:
        cursor = await asyncio.to_thread(event_watermark, root)
        snapshot = await asyncio.to_thread(_snapshot, root, scope, valid, cursor)
        yield _sse("snapshot", snapshot, cursor)
    else:
        _events, _scanned, oldest, watermark = await asyncio.to_thread(
            read_event_page, root, cursor, scope=scope, limit=page_limit
        )
        if oldest is not None and cursor < oldest - 1:
            snapshot = await asyncio.to_thread(_snapshot, root, scope, valid, watermark)
            yield _sse("resync", {"reason": "cursor_expired", "snapshot": snapshot}, watermark)
            cursor = watermark

    last_heartbeat = asyncio.get_running_loop().time()
    while not await request.is_disconnected():
        events, scanned, oldest, watermark = await asyncio.to_thread(
            read_event_page, root, cursor, scope=scope, limit=page_limit
        )
        if oldest is not None and cursor < oldest - 1:
            snapshot = await asyncio.to_thread(_snapshot, root, scope, valid, watermark)
            yield _sse("resync", {"reason": "cursor_expired", "snapshot": snapshot}, watermark)
            cursor = watermark
            continue
        if events:
            for item in events:
                yield _sse(item["event_type"], item, item["sequence"])
            cursor = scanned
            last_heartbeat = asyncio.get_running_loop().time()
        elif scanned > cursor:
            # Advance over other-scope events without exposing their contents.
            cursor = scanned
        elif asyncio.get_running_loop().time() - last_heartbeat >= heartbeat_seconds:
            yield ": heartbeat\n\n"
            last_heartbeat = asyncio.get_running_loop().time()
        await asyncio.sleep(poll_interval)


def create_app(root: str | Path = ROOT, scope: str | None = None, *, control_token: str | None = None, port: int = 9000, enforce_loopback: bool = False):
    root = Path(root).resolve()
    app = FastAPI(title="Automation Rig Monitoring")
    valid: dict[tuple[str, str], Any] = {}
    if enforce_loopback:
        @app.middleware("http")
        async def local_only(request, call_next):
            if (request.client is None or request.client.host not in {"127.0.0.1","::1"}
                    or request.headers.get("host") not in {f"127.0.0.1:{port}",f"localhost:{port}"}):
                return JSONResponse({"detail":"local_monitor_only"},status_code=403)
            return await call_next(request)
    if scope is not None and control_token is not None:
        raise ValueError("workspace_controls_not_supported")
    if scope is None:
        from engine.web_controller import install
        install(app, root, control_token, port)

    @app.get("/api/intelligence")
    def intelligence(workspace: str | None = None):
        from engine.delivery_intelligence import project
        try:
            return project(root, scope, workspace)
        except KeyError:
            raise HTTPException(404, "workspace_not_available") from None

    @app.get("/assets/{asset:path}")
    def assets(asset: str):
        from engine.platform_support import is_link_or_reparse
        fonts = {"Forma","Manus-Calligraphique","Manus","Nexus","Ratio","Regalia-Calligraphique","Regalia-Imperialis","Regalia-Monumental","Regalia-Parametrica"}
        allowed = {"observatory.css","observatory.js","sarratum/sarratum-fonts.css"} | {f"sarratum/fonts/{name}.woff2" for name in fonts}
        allowed |= {"study/sarratum.css","study/core.mjs","study/charts.mjs","study/surfaces.mjs",
                    "study/fonts/Inter_400Regular.ttf","study/fonts/Inter_700Bold.ttf",
                    "study/fonts/Forma.woff2","study/fonts/Nexus.woff2"}
        allowed |= {"canvas/"+name for name in (
            "dashboard.mjs","adapter.mjs","art.mjs","charts.mjs","core.mjs","render-charts.mjs",
            "sarratum.css","native.css","fonts/Inter_400Regular.ttf","fonts/Inter_700Bold.ttf",
            "fonts/Forma.woff2","fonts/Nexus.woff2")}
        if asset not in allowed:
            raise HTTPException(404, "asset_not_found")
        file = ROOT / "monitoring/frontend" / asset
        if not file.is_file() or file.resolve()!=file or any(is_link_or_reparse(p) for p in (file,*file.parents) if p.is_relative_to(ROOT)):
            raise HTTPException(404, "asset_not_found")
        return FileResponse(file, media_type="text/javascript" if asset.endswith(".mjs") else None, headers={"X-Content-Type-Options":"nosniff","Cache-Control":"no-cache"})

    @app.get("/intelligence", response_class=HTMLResponse)
    def intelligence_home(classic: bool = False):
        html=(ROOT / "monitoring/frontend/index.html").read_text(encoding="utf-8")
        if not classic:
            html=canvas_shell(html)
        return HTMLResponse(html,
                            headers={"Content-Security-Policy":"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self'; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"})

    def snapshot() -> dict[str, Any]:
        # Capture the cursor before reading files. Any event committed while the
        # filesystem snapshot is assembled will be replayed after this watermark.
        watermark = event_watermark(root)
        return _snapshot(root, scope, valid, watermark)

    @app.get("/api/snapshot")
    def api_snapshot():
        return snapshot()

    if scope is None:
        @app.get("/api/local-releases")
        def local_releases():
            from engine.local_mac import inventory
            return JSONResponse(inventory(root), headers={"Cache-Control":"no-store"})

        @app.get("/api/platform")
        def api_platform():
            from engine.platform_support import platform_status
            return platform_status()

        @app.get("/api/observability")
        def api_observability(days: int = 31):
            if not 1 <= days <= 31:
                raise HTTPException(status_code=400, detail="days must be between 1 and 31")
            from engine.observability import central_observability
            try:
                return central_observability(root, days=days)
            except (OSError, sqlite3.Error, ValueError, TypeError):
                raise HTTPException(status_code=503, detail="central observability unavailable") from None

    @app.get("/api/events")
    async def stream(request: Request):
        return StreamingResponse(
            _event_stream(request, root, scope, valid),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/", response_class=HTMLResponse)
    def home():
        if scope is None:
            file = root / "monitoring/frontend/index.html"
        else:
            file = next(
                (path / "monitoring/frontend/index.html" for path, manifest in discover(root) if manifest["id"] == scope),
                ROOT / "templates/monitoring/base/frontend/index.html",
            )
        html=file.read_text(encoding="utf-8")
        if html==(ROOT / "monitoring/frontend/index.html").read_text(encoding="utf-8"):
            return intelligence_home()
        return html

    return app

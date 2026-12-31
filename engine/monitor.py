"""Read-only monitoring snapshots and bounded, resumable SSE event replay."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from typing import Any, AsyncIterator

from jsonschema import ValidationError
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


def _reconcile_files(root, scope, previous, valid=None):
    """Per-connection invalidations. The durable event cursor stays authoritative.

    Watch only declared data. Never import changed code or register a tool.
    Recover missed writes on reconnect through the existing initial snapshot.
    """
    import hashlib
    from engine.delivery_intelligence import safe_json
    observed = {}
    events = []
    for path, manifest in discover(root):
        project = manifest["id"]
        if scope is not None and scope != project:
            continue
        for file in [path/"backlog.json", *sorted((path/"requirements").glob("*.json"))]:
            key = (project, file.relative_to(path).as_posix())
            name = "backlog" if key[1]=="backlog.json" else "requirements"
            old = previous.get(key)
            stat_key = None
            try:
                info = file.lstat()
                stat_key = (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                if old and (old[0] == stat_key or (len(old) == 3 and old[2] == stat_key)):
                    observed[key]=old
                    continue
                doc = check(name, safe_json(file,path))
                checksum = hashlib.sha256(json.dumps(doc,sort_keys=True,separators=(",",":")).encode()).hexdigest()
                observed[key] = (stat_key,checksum)
                if valid is not None:
                    valid[key] = doc
                if previous and (not old or old[0] is None or checksum!=old[1]):
                    events.append((name+".updated",dict(project_id=project,source="filesystem")))
            except (OSError,TypeError,ValueError,RecursionError,ValidationError) as error:
                # Keep schema warnings without parsing the same rejected byte stream on
                # each heartbeat. I/O errors are retried even when stat is unchanged.
                failed = stat_key if isinstance(error, ValidationError) else None
                observed[key] = (None, old[1] if old else None, failed)
                if old and old[0] is not None:
                    events.append(("resync",dict(project_id=project,reason="source_invalid")))
    for key in previous.keys()-observed.keys():
        events.append(("resync",dict(project_id=key[0],reason="source_removed")))
    previous.clear()
    previous.update(observed)
    return events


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

    observed = {}
    await asyncio.to_thread(_reconcile_files, root, scope, observed, valid)
    checked = asyncio.get_running_loop().time()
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
        if asyncio.get_running_loop().time() - checked >= 3:
            for kind, body in await asyncio.to_thread(_reconcile_files, root, scope, observed, valid):
                yield _sse(kind, body)
            checked = asyncio.get_running_loop().time()
        await asyncio.sleep(poll_interval)


def create_app(root: str | Path = ROOT, scope: str | None = None, *, control_token: str | None = None, port: int = 9000, enforce_loopback: bool = False, review_only: bool = False):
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
        install(app, root, control_token, port, review_only=review_only)

    # Keep only previously projected rows, scoped to this monitor and project.
    # Never restore a live KPI, an approval or a handoff from stale evidence.
    from collections import OrderedDict
    from threading import Lock
    last_backlog = OrderedDict()
    cache_lock = Lock()

    @app.get("/api/intelligence")
    def intelligence(workspace: str | None = None):
        from engine.delivery_intelligence import project
        try:
            result = project(root, scope, workspace)
            by_id = {}
            for directory, manifest in discover(root):
                if scope is None or scope == manifest["id"]:
                    by_id.setdefault(manifest["id"], []).append(directory)
            with cache_lock:
                for item in result["projects"]:
                    manifest = item["manifest"]
                    paths = by_id.get(manifest["id"], [])
                    if len(paths) != 1:
                        continue
                    path = paths[0]
                    try:
                        info = path.stat()
                        if path.resolve(strict=True) != path:
                            continue
                        source = path / "backlog.json"
                        key = (path, info.st_dev, info.st_ino, json.dumps(manifest,sort_keys=True))
                        if source.is_symlink() or not source.is_file():
                            last_backlog.pop(key, None)
                            continue
                    except OSError:
                        continue
                    if item["kpi"]["available"]:
                        last_backlog[key] = (item["backlog"],item["backlog_source"]["canonical_json_sha256"])
                        last_backlog.move_to_end(key)
                        if len(last_backlog)>32:
                            last_backlog.popitem(last=False)
                    elif key in last_backlog:
                        item["backlog"], prior = last_backlog[key]
                        item["backlog_source"].update(freshness="stale",last_valid_sha256=prior)
                        item["warnings"].append("Showing the last readable backlog for "+manifest["id"]+".")
            return result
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

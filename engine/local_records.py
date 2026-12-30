"""Bounded local applications. No templates, SQL, code or URLs from branches."""
import base64
from contextlib import closing, contextmanager
from itertools import zip_longest
from datetime import date
from decimal import Decimal
from html import escape
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
from urllib.parse import parse_qsl

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from engine import local_domain as domain, local_schedule as schedule
from engine.commissioned_inputs import canonical, digest
from engine.retained_continuation import require
from engine.publish_preflight import SECRET

KINDS = {"text","notes","date","integer","money"}


def label(value):
    require(type(value) is str and 1<=len(value)<=80 and value.strip()==value
            and value.isprintable(),"invalid_label")
    return value


def validate(app):
    require(type(app) is dict and set(app) in ({"title","fields"},{"title","fields","order","theme","print_title"},{"title","fields","order","theme","print_title","rules"}) and type(app["fields"]) is dict
            and 1<=len(app["fields"])<=18 and not SECRET.search(canonical(app)),"invalid_application")
    label(app["title"])
    if "order" in app:
        label(app["print_title"])
        require(isinstance(app["order"],list) and all(type(k) is str for k in app["order"])
                and sorted(app["order"])==sorted(app["fields"])
                and app["theme"] in ("bronze","midnight","forest"),"invalid_presentation")
    for name,field in app["fields"].items():
        require(re.fullmatch("[a-z][a-z0-9_]{0,29}",name) and type(field) is dict
                and set(field)=={"label","kind","required"} and type(field["kind"]) is str and field["kind"] in KINDS
                and type(field["required"]) is bool,"invalid_field")
        label(field["label"])
    if "rules" in app:
        domain.validate(app)
        if app["rules"]["defaults"]:
            sample={k:{"integer":"1","date":"2026-01-01","money":"1.00"}.get(f["kind"],"example")
                    for k,f in app["fields"].items()}
            values(app,{**sample,**app["rules"]["defaults"]})
    return app


def values(app,raw):
    require(set(raw)==set(app["fields"]),"incorrect_fields")
    result={}
    for k,v in raw.items():
        f=app["fields"][k]
        kind=f["kind"]
        value=v.strip()
        require(len(value)<=(2000 if kind=="notes" else 160) and "\0" not in value,"invalid_length")
        require(value or not f["required"],"missing_required_field")
        if value and kind=="date":
            require(date.fromisoformat(value).isoformat()==value,"invalid_date")
        if value and kind=="integer":
            require(re.fullmatch("-?[0-9]{1,15}",value),"invalid_number")
        if value and kind=="money":
            require(re.fullmatch(r"-?[0-9]{1,15}(?:\.[0-9]{1,2})?",value),"invalid_money")
            value=format(Decimal(value),".2f")
        result[k]=value
    require(any(result.values()),"empty_record")
    return domain.compute(app,result)


@contextmanager
def database(path,*,create=False,write=False):
    path=Path(path)
    require(path.resolve()==path,"linked_app_database")
    if create:
        path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        if not path.exists():
            os.close(os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600))
    info=path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and not info.st_mode&0o077
            and info.st_uid==os.getuid() and not path.parent.stat().st_mode&0o077,"private_database_required")
    db=sqlite3.connect(path.as_uri()+("?mode=rw" if write else "?mode=ro"),uri=True,timeout=5)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        if create:
            db.execute("CREATE TABLE IF NOT EXISTS releases(id TEXT PRIMARY KEY, body BLOB NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS changes(seq INTEGER PRIMARY KEY, id TEXT, goal TEXT UNIQUE)")
            db.execute("CREATE TABLE IF NOT EXISTS entries(id INTEGER PRIMARY KEY, rev TEXT, body TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP)")
        yield db
        db.commit()
    finally:
        db.close()


def current(db):
    return db.execute("SELECT seq,id FROM changes ORDER BY seq DESC LIMIT 1").fetchone() or (0,None)


def bundle(db,rev):
    row=db.execute("SELECT body FROM releases WHERE id=?",(rev,)).fetchone()
    require(row and digest(json.loads(row[0]))==rev,"package_integrity_failed")
    data=json.loads(row[0])
    validate(data["app"])
    return data


def health(db,rev):
    app=bundle(db,rev)["app"]
    if "rules" in app:
        count=db.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
        require(db.execute("SELECT COUNT(*) FROM app_views WHERE rev=?",(rev,)).fetchone()[0]==count and
                db.execute("SELECT COUNT(*) FROM app_keys WHERE rev=?",(rev,)).fetchone()[0]==count*len(app["rules"]["unique"]),
                "incomplete_record_projection")
        if schedule.enabled(app):
            schedule.health(db,rev,count)
    require(db.execute("PRAGMA quick_check").fetchall()==[("ok",)],"database_unhealthy")
    require('method="post"' in page(app,rev,"test",[]) and
            'class="sheet"' in page(app,rev,"",[],record=(1,"{}", "test")),"render_failed")


def source_commit(db,rev):
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='release_sources'").fetchone():
        row=db.execute("SELECT git_commit FROM release_sources WHERE id=?",(rev,)).fetchone()
        if row:
            require(re.fullmatch("[0-9a-f]{40}",row[0]),"invalid_release_source")
            return row[0]
    return None


def same_rows(left,right,sql):
    return all(a==b for a,b in zip_longest(left.execute(sql),right.execute(sql)))


@contextmanager
def release_guard(path,db,expected,active):
    """Verify a failed upgrade before releasing the writer lock. No backup files."""
    require(list(current(db))==expected,"stale_release")
    if expected==[0,None]:
        yield
        return
    # BEGIN IMMEDIATE excludes other writers. A separate read connection can
    # snapshot the last committed generation without backing up a write handle.
    with closing(sqlite3.connect(":memory:")) as copy:
        copy.execute("PRAGMA trusted_schema=OFF")
        with database(path) as reader:
            reader.backup(copy)
        require(list(current(copy))==expected and copy.execute("PRAGMA quick_check").fetchall()==[("ok",)],
                "release_snapshot_unhealthy")
        entries="SELECT id,rev,body,created FROM entries ORDER BY id"
        db.execute("SAVEPOINT release_test")
        try:
            yield
            require(same_rows(db,copy,entries),"release_changed_original_data")
            require(active(),"activation_changed")
        except Exception:
            db.execute("ROLLBACK TO release_test")
            require(same_rows(db,copy,"SELECT name,type,sql FROM sqlite_master ORDER BY name,type"),
                    "release_schema_restore_failed")
            for table in ("entries","releases","changes","release_sources","app_views","app_keys","booking_slots"):
                if copy.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
                    require(same_rows(db,copy,"SELECT * FROM "+table+" ORDER BY rowid"),"release_data_restore_failed")
            raise
        db.execute("RELEASE release_test")


def activate(path,expected,package,goal,active,*,rollback=False,commit=None):
    """One transaction. A failed probe leaves both the old pointer and records intact."""
    require(active(),"authority_changed")
    with (database(path,create=expected==[0,None] and not rollback,write=True) as db,
          release_guard(path,db,expected,active)):
        app=validate(package["app"])
        rev=digest(package)
        if rollback:
            previous=db.execute("SELECT id FROM changes ORDER BY seq DESC LIMIT 1 OFFSET 1").fetchone()
            require(previous==(rev,) and bundle(db,rev)==package,"rollback_target_changed")
        else:
            for (old,) in db.execute("SELECT id FROM releases"):
                domain.compatible(bundle(db,old)["app"],app)
            db.execute("INSERT OR IGNORE INTO releases VALUES(?,?)",(rev,canonical(package)))
        # Additive migration for Patch 23 stores. DDL rolls back with the release.
        if not rollback and commit:
            require(re.fullmatch("[a-f0-9]{40}",commit),"invalid_release_source")
            db.execute("CREATE TABLE IF NOT EXISTS release_sources(id TEXT PRIMARY KEY, git_commit TEXT NOT NULL)")
            db.execute("INSERT OR IGNORE INTO release_sources VALUES(?,?)",(rev,commit))
            require(source_commit(db,rev)==commit,"release_source_changed")
        domain.migrate(db,rev,app)
        require(expected[1]!=rev,"already_active")
        db.execute("INSERT INTO changes(id,goal) VALUES(?,?)",(rev,goal))
        health(db,rev)
        require(current(db)[1]==rev and active(),"activation_changed")
        return dict(revision=rev,previous=expected[1],generation=current(db)[0],health="passed")


CSS="""
*{box-sizing:border-box}body{margin:0;background:#f4f1eb;color:#202c30;font:17px/1.5 system-ui}
main{max-width:1040px;margin:auto;padding:5vw}header{background:radial-gradient(ellipse at 95% 0%,#41615e,transparent 66%),#12282d;color:#fff;padding:2rem;border-bottom:4px solid #b9945f}
small{letter-spacing:.16em;color:#ecd5ab}h1,h2{font-family:Georgia,serif;font-weight:400;margin:.3em 0;line-height:1.15}h1{font-size:clamp(2rem,6vw,4rem)}
form,.sheet,section{padding:1.7rem;background:white;margin-top:1.3rem;border:1px solid #d7cdbb}
form{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),1fr));gap:1rem}
input,textarea,button{font:inherit;padding:.65rem;width:100%;border:1px solid #82928d;border-radius:5px}
button{background:#183e3b;color:white;cursor:pointer;align-self:end}
a{color:#12534b}article{padding:.85rem 0;border-bottom:1px solid #dedad2}dd{white-space:pre-wrap;margin:0 0 1rem}dt{font-weight:bold}
:focus-visible{outline:3px solid #ae591b;outline-offset:4px}main{overflow-wrap:anywhere}
@media print{nav,form,section,small{display:none}header,body,.sheet{background:white;color:black;padding:0;border:0}main{padding:0}dt{break-after:avoid}dd{break-inside:avoid} @page{margin:18mm}}
"""


PALETTE = {"bronze": ("#b9945f", "#30251b"), "midnight": ("#86adce", "#152744"),
           "forest": ("#a6b68b", "#12322b")}


def page(app,rev,csrf,rows,record=None,*,day="2026-01-01",offset=0):
    title=escape(app.get("print_title",app["title"]) if record else app["title"])
    accent,base=PALETTE[app.get("theme","forest")]
    style=CSS.replace("#12282d",base).replace("#b9945f",accent).replace("#183e3b",base)
    if schedule.enabled(app):
        return schedule.page(app,rev,csrf,rows,record,style,day,offset)
    fields=[(k,app["fields"][k]) for k in app.get("order",sorted(app["fields"]))]
    out=[f'<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title><style>{style}</style><main><header><small>LOCAL RECORDS</small><h1>{title}</h1></header>']
    if record:
        key,body,created=record
        data=json.loads(body)
        out.append(f'<nav><a href="/">All records</a> · Print with ⌘P</nav><div class="sheet"><h2>Record {key}</h2>{escape(created)} UTC<dl>')
        for k,f in fields:
            out.append(f'<dt>{escape(f["label"])}</dt><dd>{escape(data[k]) if k in data else ""}</dd>')
        for c in app.get("rules",{}).get("calculations",[]):
            out.append(f'<dt>{escape(c["label"])}</dt><dd><strong>{escape(data.get(c["key"],""))}</strong></dd>')
        out.append("</dl></div>")
    else:
        out.append(f'<form method="post" action="/save"><input type="hidden" name="_csrf" value="{csrf}"><input type="hidden" name="_rev" value="{rev}">')
        for k,f in fields:
            kind=f["kind"]
            required=" required" if f["required"] else ""
            control=(f'<textarea name="{k}" maxlength="2000"{required}></textarea>' if kind=="notes" else
                     f'<input type="{"date" if kind=="date" else "text"}" maxlength="160" name="{k}"{required}>')
            out.append(f'<label>{escape(f["label"])}{" *" if required else ""}{control}</label>')
        for c in app.get("rules",{}).get("calculations",[]):
            left=escape(app["fields"][c["left"]]["label"])
            right=escape(app["fields"][c["right"]]["label"])
            out.append(f'<div><b>{escape(c["label"])}</b><br>{left} {c["op"]} {right}</div>')
        out.append('<button>Save record</button></form><section><h2>Records</h2>')
        for key,body,created in rows[:50]:
            summary=next((v for v in json.loads(body).values() if v),"")
            out.append(f'<article><a href="/record/{key}">#{key} · {escape(summary[:72])}</a> · {escape(created)} UTC</article>')
        if len(rows)>50:
            out.append(f'<a href="/?before={rows[49][0]}">Older records</a>')
        out.append('</section>')
    return "".join(out)+"</main></html>"


def server(path,port,password,workspace):
    api=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
    csrf=secrets.token_hex(32)
    host=f"127.0.0.1:{port}"
    auth=b"Basic "+base64.b64encode(("owner:"+password).encode())

    @api.middleware("http")
    async def protect(request:Request,call_next):
        if request.headers.get("host")!=host:
            return Response(status_code=403)
        if not secrets.compare_digest(request.headers.get("authorization","").encode(),auth):
            return Response(status_code=401,headers={"WWW-Authenticate":'Basic realm="Local records"'})
        response=await call_next(request)
        response.headers.update({"Cache-Control":"no-store","Referrer-Policy":"same-origin",
            "Content-Security-Policy":"default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"})
        return response

    def application(db,rev):
        data=bundle(db,rev)
        require(data["workspace"]==workspace,"workspace_changed")
        return data["app"]

    @api.get("/api/schema")
    def schema():
        with database(path) as db:
            rev=current(db)[1]
            return {"revision":rev,"app":application(db,rev)}

    @api.get("/api/records")
    def listing(before:int=2**63-1):
        with database(path) as db:
            rev=current(db)[1]
            app=application(db,rev)
            limit=min(2**63-1,max(0,before))
            rows=(db.execute("SELECT entry,body FROM app_views WHERE rev=? AND entry<? ORDER BY entry DESC LIMIT 51",(rev,limit))
                  if "rules" in app else db.execute("SELECT id,body FROM entries WHERE id<? ORDER BY id DESC LIMIT 51",(limit,))).fetchall()
            return {"revision":rev,"items":[{"id":k,"values":json.loads(v)} for k,v in rows[:50]],
                    "before":rows[49][0] if len(rows)>50 else None}

    @api.get("/api/records/{key}")
    def read_record(key:int):
        with database(path) as db:
            row=db.execute("SELECT body,created,rev FROM entries WHERE id=?",(key,)).fetchone() if 0<key<2**63 else None
            if not row:
                return Response(status_code=404)
            return {"id":key,"values":json.loads(row[0]),"created":row[1],"revision":row[2],
                    "app":application(db,row[2])}

    @api.get("/")
    def home(before:int=2**63-1,day:str|None=None,offset:int=0):
        with database(path) as db:
            rev=current(db)[1]
            app=application(db,rev)
            if schedule.enabled(app):
                selected=date.today().isoformat() if day is None else day
                try:
                    rows=schedule.agenda(db,rev,selected,offset)
                except ValueError:
                    return Response("Invalid date or page.",status_code=422)
                return HTMLResponse(page(app,rev,csrf,rows,day=selected,offset=offset))
            rows=db.execute("SELECT id,body,created FROM entries WHERE id<? ORDER BY id DESC LIMIT 51",
                            (min(2**63-1,max(0,before)),)).fetchall()
            return HTMLResponse(page(app,rev,csrf,rows))

    @api.get("/record/{key}")
    def detail(key:int):
        with database(path) as db:
            row=db.execute("SELECT id,body,created,rev FROM entries WHERE id=?",(key,)).fetchone() if 0<key<2**63 else None
            if not row:
                return Response(status_code=404)
            return HTMLResponse(page(application(db,row[3]),row[3],csrf,[],row[:3]))

    @api.post("/save")
    async def save(request:Request):
        if (request.headers.get("origin")!="http://"+host or
            request.headers.get("content-type")!="application/x-www-form-urlencoded"):
            return Response(status_code=403)
        raw=bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw)>65536:
                return Response(status_code=413)
        try:
            pairs=parse_qsl(raw.decode(),strict_parsing=True,errors="strict",max_num_fields=20,keep_blank_values=True)
            fields=dict(pairs)
            require(len(fields)==len(pairs),"duplicate_field")
            if not secrets.compare_digest(fields.pop("_csrf","").encode(),csrf.encode()):
                return Response(status_code=403)
            with database(path,write=True) as db:
                rev=current(db)[1]
                if fields.pop("_rev","")!=rev:
                    return Response("Release changed. Reload the form.",status_code=409)
                app=application(db,rev)
                data=values(app,fields)
                key=db.execute("INSERT INTO entries(rev,body) VALUES(?,?)",(rev,canonical(data).decode())).lastrowid
                if "rules" in app:
                    domain.index(db,rev,app,key,data)
            return RedirectResponse(f"/record/{key}",status_code=303)
        except ValueError as exc:
            if str(exc)=="booking_conflict":
                return Response("That equipment is already reserved for this time. Choose another slot.",status_code=409)
            if str(exc)=="invalid_booking_window":
                return Response("Use HH:MM. The end must be later than the start on the same day.",status_code=422)
            if str(exc)=="invalid_equipment_id":
                return Response("Enter an equipment ID with up to 40 letters, digits, underscores or hyphens.",status_code=422)
            if str(exc)=="unique_constraint_conflict":
                return Response("That identifier is already in use.",status_code=409)
            if str(exc).startswith("positive_required_"):
                return Response("Enter a positive value for "+str(exc)[18:],status_code=422)
            return Response("Invalid form data. Check required values, amounts and dates.",status_code=422)
    return api

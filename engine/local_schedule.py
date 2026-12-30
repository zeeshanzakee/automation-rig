"""Single-site, same-day equipment reservations in local wall time.

All writes share the private release database's BEGIN IMMEDIATE transaction.
The booking index is a per-revision projection, never a second source of data.
"""
from datetime import date, timedelta
from html import escape
import json
import re
from urllib.parse import urlencode

from engine.retained_continuation import require

PROFILE = "equipment-v1"
SLOTS = {
    "equipment": ("Equipment ID", "text"),
    "borrower": ("Borrower", "text"),
    "day": ("Date", "date"),
    "start": ("Start", "text"),
    "end": ("End", "text"),
    "notes": ("Notes", "notes"),
}


def enabled(app):
    return "schedule" in app.get("rules", {})


def fields(notes):
    return [dict(key=k, label=label, kind=kind, required=k != "notes")
            for k, (label, kind) in SLOTS.items() if notes or k != "notes"]


def validate(app):
    rules = app["rules"]
    require(rules == dict(unique=[], positive=[], calculations=[], defaults={}, aliases={}, schedule=PROFILE),
            "invalid_schedule_rules")
    schema = fields("notes" in app["fields"])
    expected = {field["key"]: {k: v for k, v in field.items() if k != "key"} for field in schema}
    require(app["fields"] == expected and app["order"] == list(expected), "invalid_schedule_fields")


def sample(app, row):
    if enabled(app):
        row.update(equipment="KIT-1", day="2026-01-01", start="09:00", end="10:00")
    return row


def normalize(row):
    # Explicit asset IDs avoid lookalike or whitespace-dependent resource names.
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}", row["equipment"]), "invalid_equipment_id")
    row["equipment"] = row["equipment"].upper()
    require(row["borrower"].isprintable(), "invalid_borrower")
    require(all(re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", row[key]) for key in ("start", "end"))
            and row["start"] < row["end"], "invalid_booking_window")
    return row


def rebuild(db, rev):
    db.execute("""CREATE TABLE IF NOT EXISTS booking_slots(
        rev TEXT, entry INTEGER, day TEXT, asset TEXT, starts TEXT, ends TEXT,
        PRIMARY KEY(rev,entry))""")
    db.execute("CREATE INDEX IF NOT EXISTS booking_asset_day ON booking_slots(rev,day,asset,starts)")
    db.execute("CREATE INDEX IF NOT EXISTS booking_agenda ON booking_slots(rev,day,starts,entry)")
    db.execute("DELETE FROM booking_slots WHERE rev=?", (rev,))


def reserve(db, rev, entry, row):
    require(db.in_transaction, "booking_transaction_required")
    slot = rev, row["day"], row["equipment"], row["end"], row["start"]
    conflict = db.execute("""SELECT 1 FROM booking_slots WHERE rev=? AND day=? AND asset=?
                              AND starts < ? AND ends > ? LIMIT 1""", slot).fetchone()
    require(conflict is None, "booking_conflict")
    db.execute("INSERT INTO booking_slots VALUES(?,?,?,?,?,?)",
               (rev, entry, row["day"], row["equipment"], row["start"], row["end"]))


def health(db, rev, count):
    require(db.execute("SELECT count(*) FROM booking_slots WHERE rev=?", (rev,)).fetchone() == (count,),
            "incomplete_schedule")
    for body, day, asset, start, end in db.execute(
            """SELECT v.body,s.day,s.asset,s.starts,s.ends FROM app_views v
               LEFT JOIN booking_slots s ON v.rev=s.rev AND v.entry=s.entry WHERE v.rev=?""", (rev,)):
        row = json.loads(body)
        require((row["day"], row["equipment"], row["start"], row["end"]) == (day, asset, start, end),
                "inconsistent_schedule")


def agenda(db, rev, day, offset):
    require(date.fromisoformat(day).isoformat() == day and 0 <= offset < 2**63, "invalid_agenda")
    return db.execute("""SELECT s.entry,v.body FROM booking_slots s
                         JOIN app_views v ON v.entry=s.entry AND v.rev=s.rev
                         WHERE s.rev=? AND s.day=? ORDER BY s.starts,s.entry LIMIT 51 OFFSET ?""",
                      (rev, day, offset)).fetchall()


STYLE = """
form.day{display:flex;align-items:end;flex-wrap:wrap;background:transparent;border:0;padding:0}
.day label{flex:1 1 12em}.day button{width:auto}.day input,.reserve input,.reserve textarea{display:block;min-width:0}
.reserve label{min-width:0}.reserve p{grid-column:1/-1;margin:0}.reserve label:has(textarea){grid-column:1/-1}
nav{display:flex;flex-wrap:wrap;gap:1.5em;padding-top:.8em}
.booking{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,10em),1fr));gap:.5em}
.booking span:first-child{font-variant-numeric:tabular-nums}.slip{font-size:1.25rem}
@media print{form.day,nav{display:none}.slip{color:black}}
"""


def page(app, rev, csrf, rows, record, css, day, offset):
    title = escape(app["print_title"] if record else app["title"])
    out = [f'''<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>{css}{STYLE}</style><main><header>
<small>EQUIPMENT RESERVATIONS</small><h1>{title}</h1></header>''']
    if record:
        key, body, created = record
        data = json.loads(body)
        url = escape("/?" + urlencode({"day": data.get("day", "")}))
        out.append(f'<nav><a href="{url}">Day agenda</a> Print with ⌘P</nav>'
                   f'<div class="sheet"><h2>Reservation #{key}</h2><dl class="slip">')
        for field in app["order"]:
            out.append(f'<dt>{escape(app["fields"][field]["label"])}</dt>'
                       f'<dd>{escape(data.get(field, ""))}</dd>')
        out.append(f'</dl>Booked {escape(created)} UTC · Reservation times are local.</div>')
    else:
        d = date.fromisoformat(day)
        selected = d.isoformat()
        out.append(f'''<form class="day" method="get" action="/">
<label>Day agenda<input type="date" required name="day" value="{selected}"></label>
<button>View day</button></form><nav>''')
        for shift, label in [(-1, "Previous day"), (1, "Next day")]:
            if 1 <= d.toordinal() + shift <= date.max.toordinal():
                out.append(f'<a href="/?day={d + timedelta(days=shift)}">{label}</a>')
        out.append(f'</nav><section><h2>{d.strftime("%A, %d %B %Y")}</h2>')
        if not rows:
            out.append('<p>No reservations on this day.</p>')
        for key, body in rows[:50]:
            data = json.loads(body)
            out.append(f'''<article class="booking">
<span>{escape(data["start"])} – {escape(data["end"])}</span>
<a href="/record/{key}">{escape(data["equipment"])} · #{key}</a>
<span>{escape(data["borrower"])}</span></article>''')
        out.append('<nav>')
        if offset:
            out.append(f'<a href="/?day={selected}&amp;offset={max(0, offset-50)}">Earlier</a>')
        if len(rows) > 50:
            out.append(f'<a href="/?day={selected}&amp;offset={offset+50}">Later</a>')
        out.append(f'''</nav></section>
<form method="post" action="/save" class="reserve">
<input type="hidden" name="_csrf" value="{escape(csrf)}"><input type="hidden" name="_rev" value="{escape(rev)}">
<p><b>Reserve equipment</b> · Same day, local time. Equipment IDs are case insensitive.</p>
<label>Equipment ID<input required name="equipment" maxlength="40" pattern="[A-Za-z0-9][A-Za-z0-9_\\-]{{0,39}}" placeholder="KIT-1"></label>
<label>Borrower<input required name="borrower" maxlength="160"></label>
<label>Date<input required name="day" type="date" value="{selected}"></label>
<label>Start<input required name="start" type="time"></label>
<label>End<input required name="end" type="time"></label>''')
        if "notes" in app["fields"]:
            out.append('<label>Notes (optional)<textarea name="notes" maxlength="2000"></textarea></label>')
        out.append('<button>Reserve</button></form>')
    return "".join(out) + "</main></html>"

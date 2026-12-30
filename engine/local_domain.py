"""A finite local business vocabulary. Nothing from an application is evaluated as code."""
from decimal import Decimal, localcontext
import json
import sqlite3
import re

from engine import local_schedule as schedule
from engine.commissioned_inputs import canonical
from engine.retained_continuation import require


def key(text):
    name="_".join(text.lower().split())
    require(re.fullmatch("[a-z][a-z0-9_]{0,29}",name),"clarify_field_name")
    return name


def interpret(text):
    """Unrecognised sentences fail with their position instead of being dropped."""
    require(type(text) is str and 0<len(text)<=4096 and all(c.isprintable() or c in "\r\n" for c in text),"invalid_description")
    sentences=[s.strip() for s in re.split(r"(?:[.;](?=\s|$)|\n)",text.strip()) if s.strip()]
    require(sentences,"description_required")
    title=re.fullmatch(r"(?:build|make|create|i want|i need) (?:an? )?([\w &'-]{1,65}?) (?:web )?(?:app|application|register)",sentences[0],re.I)
    require(title,"clarify_title_start_with_build_a_named_app")
    app=dict(title=title[1],print_title=title[1],theme="forest",fields=[])
    rules=dict(unique=[],positive=[],calculations=[],defaults={},aliases={})
    seen=set()
    for number,s in enumerate(sentences[1:],2):
        require(len(s)<=1024,"sentence_too_long")
        if re.fullmatch("schedule equipment reservations",s,re.I):
            require(number==2,"clarify_schedule_first")
            rules["schedule"]=schedule.PROFILE
            app["fields"]=schedule.fields(False)
        elif re.fullmatch("include optional notes",s,re.I) and "schedule" in rules:
            require("@notes" not in seen,"duplicate_notes")
            seen.add("@notes")
            app["fields"]=schedule.fields(True)
        elif m:=re.fullmatch(r"(?:track|record|capture|collect) (.+)",s,re.I):
            require("schedule" not in rules,"clarify_unsupported_schedule_fields")
            for part in re.split(r",\s*(?:and )?| and ",m[1],flags=re.I):
                f=re.fullmatch(r"(?:(optional|required) )?([\w ]+?) (?:as )?(text|notes|date|integer|money|number|amount|currency|aud|whole number)",part.strip(),re.I)
                require(f,"clarify_field_type_sentence_"+str(number))
                k=key(f[2])
                require(k not in seen,"duplicate_field_"+k)
                seen.add(k)
                kind=f[3].lower()
                require(kind!="number","clarify_integer_or_money_"+k)
                app["fields"].append(dict(key=k,label=f[2].strip(),kind={"aud":"money","currency":"money","amount":"money","whole number":"integer"}.get(kind,kind),
                                          required=(f[1] or "").lower()!="optional"))
        elif m:=re.fullmatch(r"([\w ]+) must be (unique|positive)",s,re.I):
            rules[m[2].lower()].append(key(m[1]))
        elif m:=re.fullmatch(r"(?:calculate|compute) ([\w ]+?) (?:as|=) ([\w ]+?) (times|plus|minus|\*|\+|-) ([\w ]+)",s,re.I):
            op=m[3].lower()
            rules["calculations"].append(dict(key=key(m[1]),label=m[1],left=key(m[2]),right=key(m[4]),
                                             op={"times":"*","plus":"+","minus":"-"}.get(op,op)))
        elif m:=re.fullmatch(r"(?:use|choose) (?:the )?(forest|bronze|midnight)(?: theme)?",s,re.I):
            require("@theme" not in seen,"duplicate_theme")
            seen.add("@theme")
            app["theme"]=m[1].lower()
        elif m:=re.fullmatch(r"print (?:as|a|an) ([\w &'-]{1,65})",s,re.I):
            require("@print" not in seen,"duplicate_print_title")
            seen.add("@print")
            app["print_title"]=m[1]
        else:
            raise ValueError("clarify_unsupported_sentence_"+str(number))
    require(app["fields"],"clarify_required_fields")
    app["rules"]=rules
    return app


def validate(app):
    fields=app["fields"]
    rules=app["rules"]
    if type(rules) is dict and schedule.enabled(app):
        return schedule.validate(app)
    require(type(rules) is dict and set(rules)=={"unique","positive","calculations","defaults","aliases"},"invalid_rules")
    for kind in ("unique","positive"):
        names=rules[kind]
        require(type(names) is list and all(type(k) is str and k in fields and fields[k]["required"]
                and (fields[k]["kind"] in ("money","integer") if kind=="positive" else fields[k]["kind"]!="notes")
                for k in names) and len(names)==len(set(names)),"invalid_"+kind+"_fields")
    for kind in ("defaults","aliases"):
        mapping=rules[kind]
        require(type(mapping) is dict and all(k in fields and isinstance(v,str) and len(v)<=160
                for k,v in mapping.items()),"invalid_"+kind)
    aliases=rules["aliases"]
    require(len(set(aliases.values()))==len(aliases) and all(key(v)==v and v not in fields for v in aliases.values()),
            "ambiguous_alias")
    calcs=rules["calculations"]
    require(type(calcs) is list and len(calcs)<=8,"invalid_calculations")
    used=set(fields)
    for c in calcs:
        require(type(c) is dict and set(c)=={"key","label","op","left","right"} and
                all(type(v) is str for v in c.values()) and c["op"] in ("+","-","*") and
                key(c["key"])==c["key"] and c["key"] not in used and c["label"].isprintable() and
                0<len(c["label"])<=80,"invalid_calculation")
        a,b=c["left"],c["right"]
        require(all(k in fields and fields[k]["required"] for k in (a,b)),"missing_calculation_inputs")
        kinds=sorted([fields[a]["kind"],fields[b]["kind"]])
        require(kinds==(["integer","money"] if c["op"]=="*" else ["money","money"]),"ambiguous_calculation_units")
        used.add(c["key"])


def compute(app,row):
    rules=app.get("rules",{})
    if schedule.enabled(app):
        return schedule.normalize(row)
    for k in rules.get("positive",[]):
        require(Decimal(row[k])>0,"positive_required_"+k)
    with localcontext() as ctx:
        ctx.prec=48
        for c in rules.get("calculations",[]):
            a,b=Decimal(row[c["left"]]),Decimal(row[c["right"]])
            value=a*b if c["op"]=="*" else a+b if c["op"]=="+" else a-b
            row[c["key"]]=format(value,".2f")
    return row


def compatible(old,new):
    require("rules" not in old or "rules" in new,"implicit_downgrade_denied")
    require(schedule.enabled(old)==schedule.enabled(new),"application_profile_changed")
    mapping={v:k for k,v in new.get("rules",{}).get("aliases",{}).items()}
    for k,f in old["fields"].items():
        dest=mapping.get(k,k)
        require(dest in new["fields"] and new["fields"][dest]["kind"]==f["kind"],"destructive_schema_change")
    require(len({mapping.get(k,k) for k in old["fields"]})==len(old["fields"]),"ambiguous_rename")


def project(app,row,source):
    from engine.local_records import values
    rules=app["rules"]
    defaults=rules["defaults"]
    aliases=rules["aliases"]
    reverse={v:k for k,v in source.get("rules",{}).get("aliases",{}).items()}
    result={}
    for k,f in app["fields"].items():
        name=k if k in source["fields"] else aliases.get(k,reverse.get(k))
        if name in source["fields"]:
            require(f["kind"]==source["fields"][name]["kind"],"incompatible_field")
            result[k]=row[name]
        else:
            result[k]=defaults.get(k,"")
    return values(app,result)


def index(db,rev,app,entry,row):
    try:
        if schedule.enabled(app):
            schedule.reserve(db,rev,entry,row)
        db.execute("INSERT INTO app_views VALUES(?,?,?)",(rev,entry,canonical(row).decode()))
        for k in app["rules"]["unique"]:
            value=str(int(row[k])) if app["fields"][k]["kind"]=="integer" else row[k]
            if app["fields"][k]["kind"]=="money" and Decimal(value)==0:
                value="0.00"
            db.execute("INSERT INTO app_keys VALUES(?,?,?,?)",(rev,k,value,entry))
    except sqlite3.IntegrityError:
        raise ValueError("unique_constraint_conflict") from None


def migrate(db,rev,app):
    if "rules" not in app:
        return
    db.execute("CREATE TABLE IF NOT EXISTS app_views(rev TEXT, entry INTEGER, body TEXT, PRIMARY KEY(rev,entry))")
    db.execute("CREATE TABLE IF NOT EXISTS app_keys(rev TEXT, field TEXT, value TEXT, entry INTEGER, PRIMARY KEY(rev,field,value))")
    db.execute("DELETE FROM app_views WHERE rev=?",(rev,))
    db.execute("DELETE FROM app_keys WHERE rev=?",(rev,))
    if schedule.enabled(app):
        schedule.rebuild(db,rev)
    from engine.local_records import bundle
    schemas={}
    for entry,body,origin in db.execute("SELECT id,body,rev FROM entries ORDER BY id"):
        if origin not in schemas:
            schemas[origin]=bundle(db,origin)["app"]
        try:
            index(db,rev,app,entry,project(app,json.loads(body),schemas[origin]))
        except ValueError as exc:
            raise ValueError("migration_rejected_record_"+str(entry)) from exc

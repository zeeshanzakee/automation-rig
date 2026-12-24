"""Sarratum's bounded structured design and deterministic visual checks."""
import html, math, json, hashlib
from pathlib import Path
from engine.commissioned_inputs import unique,digest,safe_relative

PROFILE_PATH=Path(__file__).resolve().parents[2]/"templates/design/profiles.json"
def assess(value):
    return {"requirement_ids":sorted(unique(value["requirements"])),"visual_required":value["visual_required"],
            "mode":value["mode"],"missing":[k for k in ("audience","goal") if not value[k].strip()]}
def retrieve_patterns(value):
    profiles=json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
    profile=profiles[value["mode"]]
    if value["mode"]=="sarratum":
        # Trusted, repository-relative reference only. Do not ingest untrusted
        # request-provided files or duplicate the normative creative baseline.
        root=PROFILE_PATH.parents[2]
        reference=profile["reference"]
        for key,expected in (("standard","templates/design/sarratum/Sarratum-Design-Language-v1.0.md"),("starter_tokens","templates/design/sarratum/sarratum.tokens.json")):
            path=root/expected
            if reference[key]!=expected or path.resolve(strict=True)!=path or hashlib.sha256(path.read_bytes()).hexdigest()!=reference[key+"_sha256"]:
                raise ValueError("sarratum_reference_identity_mismatch")
    return {"profile":profile,"version":profiles["version"]}
def define_experience(value):
    screens=unique(value["screens"]);issues=[]
    for screen in screens.values():
        for target in screen["next"]:
            if target not in screens:issues.append("unknown_target:"+target)
    seen=set();todo=[value["entry"]]
    while todo:
        s=todo.pop()
        if s in seen or s not in screens:continue
        seen.add(s);todo.extend(screens[s]["next"])
    if value["entry"] not in screens:issues.append("entry_missing")
    issues.extend("unreachable:"+k for k in sorted(set(screens)-seen))
    return {"screens":list(screens.values()),"issues":issues,"valid":not issues}
def luminance(color):
    nums=[int(color[i:i+2],16)/255 for i in (1,3,5)]
    lin=[v/12.92 if v<=0.04045 else ((v+0.055)/1.055)**2.4 for v in nums]
    return sum(a*b for a,b in zip(lin,(.2126,.7152,.0722)))
def contrast(a,b):
    x,y=sorted((luminance(a),luminance(b)))
    return (y+.05)/(x+.05)
def define_language(value):
    tokens=unique(value["colors"]);checks=[]
    for row in value["contrast_pairs"]:
        fg,bg=row["foreground"],row["background"]
        if fg not in tokens or bg not in tokens:raise ValueError("unknown_token")
        ratio=contrast(tokens[fg]["hex"],tokens[bg]["hex"])
        checks.append({"foreground":fg,"background":bg,"ratio":round(ratio,4),"minimum":row["minimum"],"passed":ratio>=row["minimum"]})
    return {"tokens":value["colors"],"checks":checks,"valid":bool(checks) and all(x["passed"] for x in checks)}
def compose(value):
    elems=unique(value["elements"]);w,h=value["width"],value["height"];issues=[]
    for r in elems.values():
        x,y,bw,bh=r["rect"]
        if x<0 or y<0 or bw<=0 or bh<=0 or x+bw>w or y+bh>h:issues.append("bounds:"+r["id"])
    return {"contract":value,"contract_sha256":digest(value),"issues":issues,"valid":bool(elems) and not issues}
def prototype(value):
    # Escaped static wireframe only; no script, arbitrary HTML or network.
    elems=unique(value["elements"])
    sections="".join("<section><h2>"+html.escape(r["label"])+"</h2></section>" for r in elems.values())
    return {"html":"<!doctype html><html lang=\"en\"><meta charset=\"utf-8\"><title>"+html.escape(value["title"])+"</title><main>"+sections+"</main></html>","interactive":False}
def manage_assets(value):
    rows=unique(value["assets"]);issues=[]
    seen=set()
    for r in rows.values():
        if not safe_relative(r["path"]) or r["path"] in seen:issues.append("invalid_or_duplicate_path:"+r["id"])
        if not r["license"].strip() or not r["provenance"].strip():issues.append("provenance_missing:"+r["id"])
        seen.add(r["path"])
    return {"assets":list(rows.values()),"issues":issues,"valid":not issues,"generated":False}
def compare_visual(value):
    expected=unique(value["expected"]);actual=unique(value["observed"])
    issues=[];tol=value["tolerance"];w,h=value["width"],value["height"]
    if value["expected_environment"]!=value["observed_environment"]:issues.append("environment_mismatch")
    for k in sorted(set(expected)-set(actual)):issues.append("missing:"+k)
    for k in sorted(set(actual)-set(expected)):issues.append("unexpected:"+k)
    for k in sorted(set(expected)&set(actual)):
        e,o=expected[k],actual[k]
        if any(abs(a-b)>tol for a,b in zip(e["rect"],o["rect"])):issues.append("geometry:"+k)
        if e["styles"]!=o["styles"]:issues.append("style:"+k)
        if e["focus_order"]!=o["focus_order"]:issues.append("focus_order:"+k)
        if e["visible"]!=o["visible"]:issues.append("visibility:"+k)
        x,y,bw,bh=o["rect"]
        if o["visible"] and (x<0 or y<0 or bw<=0 or bh<=0 or x+bw>w or y+bh>h):issues.append("overflow:"+k)
    declared={tuple(sorted(pair)) for pair in value["allowed_overlaps"]}
    visible=sorted(k for k,r in actual.items() if r["visible"])
    for i,k in enumerate(visible):
        x,y,bw,bh=actual[k]["rect"]
        for l in visible[i+1:]:
            a,b,c,d=actual[l]["rect"]
            if min(x+bw,a+c)>max(x,a) and min(y+bh,b+d)>max(y,b) and (k,l) not in declared:issues.append("overlap:"+k+":"+l)
    pixels=value["pixels"];diff=None
    if pixels is not None:
        # Packed pre-captured RGB samples; exact same environment and length.
        x,y=pixels["expected_rgb_hex"],pixels["observed_rgb_hex"]
        if len(x)!=len(y) or len(x)%6 or value["expected_environment"]!=value["observed_environment"]:issues.append("pixel_input_mismatch")
        else:
            diff=sum(x[i:i+6].lower()!=y[i:i+6].lower() for i in range(0,len(x),6))
            if diff>pixels["max_changed_pixels"]:issues.append("pixel_difference")
    return {"issues":issues,"checks_passed":bool(expected) and not issues,"changed_pixels":diff,
            "capture_verified":False,"basis":"supplied_measurements_only"}


def registered_assess(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'design.assess', ['design.read'], assess)


def registered_retrieve_patterns(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'design.retrieve_patterns', ['design.read'], retrieve_patterns)


def registered_define_experience(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'design.define_experience', ['design.propose'], define_experience)


def registered_define_language(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'design.define_language', ['design.propose'], define_language)


def registered_compose(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'design.compose', ['design.propose'], compose)


def registered_prototype(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'design.prototype', ['design.propose'], prototype)


def registered_manage_assets(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'design.manage_assets', ['design.propose'], manage_assets)


def registered_validate(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'design.validate', ['design.read'], compare_visual)

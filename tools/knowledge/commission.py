"""Scoped supplied knowledge projections, no cross-project sharing."""
from engine.commissioned_inputs import digest,unique
from collections import Counter

def capture(v):
    items=unique(v["lessons"])
    return {"proposals":[{**r,"lesson_sha256":digest(r),"status":"proposed"} for _,r in sorted(items.items())],"stored":False}
def deduplicate(v):
    rows=unique(v["lessons"]);groups={}
    for k,r in sorted(rows.items()):
        key=digest({"summary":r["summary"],"category":r["category"]})
        groups.setdefault(key,[]).append(k)
    return {"duplicate_groups":[ids for ids in groups.values() if len(ids)>1],"unique_count":len(groups),"deleted":False}
def aggregate(v):
    rows=unique(v["records"]);counts=Counter(r["status"] for r in rows.values());tokens=sum(r["tokens"] for r in rows.values())
    return {"counts":dict(sorted(counts.items())),"supplied_tokens":tokens,"actual_usage_verified":False}
def patterns(v):
    rows=unique(v["records"]);counts=Counter(r["category"] for r in rows.values())
    return {"repeated":[{"category":k,"count":n} for k,n in sorted(counts.items()) if n>=v["threshold"]],"recommendations_approved":False}
def recommend(v):
    cats=Counter(r["category"] for r in unique(v["records"]).values())
    return {"proposals":[{"category":k,"observed_count":n,"action":"Review recurring issue and propose reusable guidance"} for k,n in sorted(cats.items()) if n>=v["threshold"]],"approved":False}
def effectiveness(v):
    if v["baseline_count"]<=0 or v["current_count"]<=0:raise ValueError("empty_sample")
    a=v["baseline_total"]/v["baseline_count"];b=v["current_total"]/v["current_count"]
    return {"baseline_mean":round(a,3),"current_mean":round(b,3),"relative_change_percent":round((b-a)/a*100,3) if a else None,"causality_established":False}
def synchronise_plan(v):
    before=unique(v["indexed"]);after=unique(v["sources"])
    return {"add":sorted(after.keys()-before.keys()),"remove_candidates":sorted(before.keys()-after.keys()),
            "update":sorted(k for k in before.keys()&after.keys() if before[k]["sha256"]!=after[k]["sha256"]),"vector_mutation_performed":False}


def registered_preview_lessons(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'knowledge.preview_lessons', ['knowledge.read'], capture)


def registered_review_duplicates(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'knowledge.review_duplicates', ['knowledge.read'], deduplicate)


def registered_aggregate_supplied_metrics(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'knowledge.aggregate_supplied_metrics', ['knowledge.read'], aggregate)


def registered_detect_supplied_patterns(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'knowledge.detect_supplied_patterns', ['knowledge.read'], patterns)


def registered_preview_recommendations(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'knowledge.preview_recommendations', ['knowledge.read'], recommend)


def registered_compare_supplied_baselines(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'knowledge.compare_supplied_baselines', ['knowledge.read'], effectiveness)


def registered_preview_synchronisation(payload, context):
    from engine.commissioned_inputs import evaluate
    return evaluate(payload, context, 'knowledge.preview_synchronisation', ['knowledge.read'], synchronise_plan)

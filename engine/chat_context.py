"""Scoped, deterministic conversational retrieval. No filesystem, provider or vector authority."""
from dataclasses import dataclass
import hashlib
import json
import re

from engine.ai_gateway import _canonical_bytes, payload_metrics
from engine.knowledge.indexer import Source
from engine.retained_continuation import require
from providers.codex_cli import CodexCLIAdapter

POLICY = "chat-projection-v2"
CARD, BROAD, TARGET, HISTORY, DATA = 720, 1200, 6000, 2000, 10500
BASE = ("id", "title", "status", "description", "acceptance_criteria", "decision")
AC = "acceptance_criteria"
GROUPS = {
    "criteria": (AC, "negative_acceptance_criteria", "acceptance_criteria_refs"),
    "intent": ("description", "decision"),
    "tests": ("required_tests", "test_refs", "expected_evidence", "evidence_status"),
    "planning": ("priority", "dependencies", "milestone_ref", "target_milestone", "owner",
                 "dispatchable", "parent_id", "release", "target_release", "epic_ref", "classification", "type"),
    "links": ("requirement_refs", "non_functional_requirement_refs", "architecture_refs", "related_backlog_refs"),
    "implementation": ("scope", "implementation_steps", "exclusions", "stop_conditions",
                       "files_to_read", "files_to_modify", "input_contract", "output_contract"),
    "readiness": ("design_approval", "readiness", "preconditions", "required_permissions_review",
                  "required_permissions", "definition_of_ready.required", "definition_of_ready.status",
                  "definition_of_done.required"),
}
FIELDS = tuple(dict.fromkeys((*BASE, *(k for group in GROUPS.values() for k in group))))
ROLES = {
    "Adam": "intent criteria links", "Mary": "criteria links implementation readiness",
    "Aharon": "links planning implementation", "David": "planning readiness",
    "Idris": "criteria implementation tests", "Noah": "criteria tests",
    "Solomon": "criteria tests readiness", "Moshe": "planning readiness tests",
    "Khwarizmi": "links tests planning", "Sarratum": "links readiness criteria",
}
STOP = set("what are is in on show me tell can you please the for of to about a and this give list my which how does".split())
# Match complete references, including unknown/foreign positional references. No paths are opened.
MENTION = re.compile(r"(?<![\w./-])(?:[\w./-]+\.json#[\w.-]+|[\w][\w.-]*)", re.I)
IDENTIFIER = re.compile(r"([a-z][\w.-]*?)-\d[\w.-]*")
OFFSET = re.compile(r"\bcriteria\s+from\s+(\d{1,5})\b", re.I)


def encoded(value):
    return _canonical_bytes(value).decode()


def size(value):
    return len(_canonical_bytes(value))


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True)
class Record(Source):
    """Only the inherited card may leave the compiler for semantic discovery."""
    projection: str
    record_hash: str
    document_hash: str

    def card(self):
        return Source(self.source_id, self.scope, self.source_ref, self.text)


class Snapshot(list):
    def __init__(self):
        super().__init__()
        self.document_hashes = {}


def safe_values(fields, safe):
    # Check the raw strings too. JSON escaping can hide whitespace and quoted keys.
    return (safe(json.dumps(fields, ensure_ascii=False, sort_keys=True))
            and all(safe(item) for value in fields.values()
                    for item in (value if isinstance(value, list) else [value]) if isinstance(item, str)))


def project(row, scope, ref, document_hash, safe):
    legacy = {k: row[k] for k in BASE if k in row and (type(row[k]) is str or
              (k == AC and type(row[k]) is list and all(type(x) is str for x in row[k])))}
    if not legacy or not safe_values(legacy, safe):
        return None
    fields, withheld = {}, []
    for key in FIELDS:
        outer, _, inner = key.partition(".")
        if outer not in row:
            continue
        value = row[outer]
        if inner and isinstance(value, dict):
            if inner not in value:
                continue
            value = value[inner]
        elif inner:
            withheld.append(key)
            continue
        typed = (type(value) is str or (key not in BASE and type(value) is list and all(type(x) is str for x in value)))
        if key == "dispatchable":
            typed = type(value) is bool
        if key == AC:
            typed = type(value) is list and all(type(x) is str for x in value)
        if key == "required_permissions":
            typed = type(value) is list and all(isinstance(x, str) and re.fullmatch(r"[\w.-]{1,100}", x) for x in value)
        if typed and safe_values({key: value}, safe):
            fields[key] = value
        else:
            withheld.append(key)
    name = fields.get("id", "")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,60}", name):
        name = ref
    full = encoded(dict(fields=fields, withheld=withheld))
    require(len(full.encode()) <= 65536 and safe(full), "chat_record_limit_or_unsafe")
    hint = {}
    for key in BASE:
        if key in fields and size({**hint, key: fields[key]}) <= CARD:
            hint[key] = fields[key]
    return Record(name, scope, ref, encoded(hint), full, sha(full), document_hash)


def validate(rows, scope, safe):
    require(len(rows) <= 1000 and len({r.source_ref for r in rows}) == len({r.source_id for r in rows}) == len(rows)
            and sum(len((r.source_id + r.source_ref + r.text).encode()) for r in rows) <= 1048576
            and all(r.scope == scope and all(x.strip() and safe(x) for x in (r.source_id, r.source_ref, r.text))
                    for r in rows), "source_limit_or_duplicate")


def tokens(value):
    return set(re.findall(r"[^\W_]+", value.casefold())) - STOP


def fields_of(row):
    if not isinstance(row, Record):
        return {"description": row.text}
    require(sha(row.projection) == row.record_hash, "source_projection_changed")
    return json.loads(row.projection)["fields"]


def select(rows, message):
    """None signals that the trusted host may try its scoped semantic backend."""
    query = re.sub(r"^@[\w-]+[\s,:]*", "", message).strip()
    by_key = {}
    # Reserve known source families, never arbitrary model names or local run IDs.
    prefixes = {"rig", "req", "adr", "nfr"}
    for row in rows:
        identifier = IDENTIFIER.fullmatch(row.source_id.casefold())
        if identifier:
            prefixes.add(identifier[1])
        for key in (row.source_id, row.source_ref):
            by_key.setdefault(key.casefold(), {})[row.source_ref] = row
    explicit = {}
    for match in MENTION.finditer(query):
        key = match[0].rstrip(".").casefold()
        possible = by_key.get(key, {})
        identifier = IDENTIFIER.fullmatch(key)
        if possible or ".json#" in key or (identifier and identifier[1] in prefixes):
            if len(possible) != 1:
                return "unresolved", []
            explicit.update(possible)
    if explicit:
        require(len(explicit) <= 4, "request_at_most_four_sources")
        return "exact", list(explicit.values())
    terms = tokens(query)
    if not terms:
        return "none", []
    ranked = []
    for row in rows:
        weights = {}
        fields = fields_of(row)
        for key, value in fields.items():
            weight = 4 if key in ("title", "id") else 3 if key in BASE else 2
            for term in terms & tokens(encoded(value)):
                weights[term] = max(weight, weights.get(term, 0))
        if len(weights) >= min(2, len(terms)):
            ranked.append((query.casefold() != str(fields.get("title", "")).casefold(),
                           -len(weights), -sum(weights.values()), row.source_id, row.source_ref, row))
    if ranked:
        return "keyword", [item[-1] for item in sorted(ranked)[:4]]
    return None, []


def priorities(message, who, fields):
    lower = message.casefold()
    first = []
    for key in FIELDS:
        if key in fields and re.search(r"\b" + re.escape(key.replace("_", " ")) + r"\b", lower.replace("_", " ")):
            first.append(key)
    if re.search(r"\bnegative\b", lower):
        first.insert(0, "negative_acceptance_criteria")
    for name, pattern in (("criteria", r"criteria|criterion|acceptance"), ("tests", r"test|evidence"),
                          ("planning", r"dependenc|priority|owner"), ("links", r"references|links")):
        if re.search(pattern, lower):
            first.extend(GROUPS[name])
    terms = tokens(MENTION.sub(lambda m: "" if any(c.isdigit() for c in m[0]) else m[0], message))
    matches = sorted(fields, key=lambda k: -len(terms & tokens(encoded(fields[k]))))
    # A direct field request takes precedence over role enrichment.
    if first:
        return [k for k in dict.fromkeys(first+["title"]) if k in fields and k not in ("id", "status")]
    first.extend(k for k in matches if k not in ("id", "status") and terms & tokens(encoded(fields[k])))
    first.append("title")
    for name in ROLES[who].split():
        first.extend(GROUPS[name])
    return [k for k in dict.fromkeys(first + list(fields)) if k in fields and k not in ("id", "status")]


def excerpt(row, message, who, limit, safe, offset=0):
    """Pack whole atoms in order. List ranges are zero-based, end-exclusive."""
    ref = row.source_ref
    fields = fields_of(row)
    record = isinstance(row, Record)
    start = offset
    if start:
        require(type(fields.get(AC)) is list and start < len(fields[AC]), "criteria_index_out_of_range")
    included = {k: fields[k] for k in ("id", "status") if k in fields}
    withheld = json.loads(row.projection)["withheld"] if record else []

    def render():
        omitted = {}
        for k, value in fields.items():
            if type(value) is list:
                lo = start if k == AC else 0
                hi = lo + len(included.get(k, []))
                if lo or hi < len(value) or k not in included:
                    omitted[k] = dict(start=lo, end=hi, total=len(value)) if k == AC else [hi,len(value)]
            elif k not in included:
                omitted[k] = 1
        envelope = dict(included=included, partial=bool(omitted or withheld), omitted=omitted, withheld=withheld)
        return dict(ref=ref, text=encoded(envelope) if record else row.text), envelope

    if record:
        for key in priorities(message, who, fields):
            value = fields[key]
            if type(value) is list and value:
                for atom in value[start if key == AC else 0:]:
                    included.setdefault(key, []).append(atom)
                    if size(render()[0]) > limit:
                        included[key].pop()
                        if not included[key]:
                            del included[key]
                        break
            else:
                included[key] = value
                if size(render()[0]) > limit:
                    del included[key]
    prompt, env = render()
    require(size(prompt) <= limit and safe(prompt["text"]), "narrow_source_request")
    if record and re.search(r"\bcriteria\b", message, re.I) and fields.get(AC) and "negative" not in message.casefold():
        require(included.get(AC), "narrow_source_request")
    meta = dict(source_id=row.source_id, source_ref=ref, record_sha256=row.record_hash if record else sha(row.text),
                document_sha256=row.document_hash if record else None, excerpt_sha256=sha(prompt["text"]),
                fields=list(included) if record else [], partial=env["partial"] if record else False,
                ranges={key: [start if key == AC else 0, (start if key == AC else 0) + len(v)]
                        for key, v in included.items() if type(v) is list})
    return prompt, meta


def compile_input(scope, message, who, memory, mode, rows, safe):
    require(len(rows) <= 4 and 0 < len(message) <= 3000 and safe(message), "invalid_chat_input")
    data = dict(workspace=scope, message=message, memory=[], retrieval=mode, sources=[])
    allowance = min(TARGET, DATA - size(data) + 2)
    require(allowance >= 2, "message_too_large")
    match = OFFSET.search(message)
    if re.search(r"\bcriteria\s+from\s+(?![a-z][\w.-]*-\d|[\w./-]+\.json#)", message, re.I):
        require(match and mode == "exact" and len(rows) == 1
                and 0 < int(match[1]) <= len(fields_of(rows[0]).get(AC, [])), "criteria_index_out_of_range")
    meta = []
    if rows:
        per = (allowance - 1) // len(rows) - 1
        if mode != "exact":
            per = min(BROAD, per)
        for row in rows:
            require(row.scope == scope, "wrong_scope")
            prompt, info = excerpt(row, message, who, per, safe, int(match[1])-1 if match else 0)
            data["sources"].append(prompt)
            meta.append(info)
    for text in reversed(memory):
        require(safe(text), "unsafe_or_empty_message")
        data["memory"].insert(0, text)
        if size(data["memory"]) > HISTORY or size(data) > DATA:
            data["memory"].pop(0)
    require(size(data) <= DATA and size(data["sources"]) <= TARGET and safe(encoded(data)), "message_too_large")
    return data, meta


def measure(call, schema):
    payload = {k: call[k] for k in ("input", "context_refs", "reason", "edit_scope", "operation")}
    payload["output_schema"] = schema
    metrics = payload_metrics(payload)
    cli_bytes = CodexCLIAdapter.local_prompt_bytes(payload) + len(json.dumps(schema, separators=(",", ":")).encode())
    require(max(metrics["local_payload_bytes"], cli_bytes) <= call["budget"]["max_local_context_bytes"],
            "message_too_large")
    return dict(**metrics, cli_with_schema_bytes=cli_bytes,
                input_bytes=size(call["input"]), component_bytes={k: size(v) for k, v in call["input"].items()})

"""David's approved plan is immutable. Only a trusted host can supply live decisions.

Commands and observations never grant authority. Only the registered workflow
executor performs work. Command checkpoints and outbox events commit together.
"""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from engine.state import WorkflowAdmission
import re
import sqlite3
import time

from engine.engineering_review import digest
from engine.events import enqueue_event
from engine.obligation_graph import plan_waves, _scope, _scope_conflict
from engine.publish_preflight import SECRET
from engine.registry import ROOT
from engine.runtime_paths import shared_state_database
from engine.workflow import execute_registered_skill, resolve_agent_skill_subset

VERSION = "coordination-v1"
EVENT = "coordination.transition"
IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
PROJECT = re.compile(r"[a-z][a-z0-9-]{0,62}")
HASH = re.compile(r"[0-9a-f]{64}")
SENSITIVE = re.compile(rb"(?i)(?:password|authorization|bearer|credential|api[_-]?key|secret|token|private[_-]?key|ssh-rsa|sk-[a-z0-9_-]{16,})")
# Explicit deterministic skills only. No grant, delegation, promotion or model route.
SKILLS = frozenset({
    "common.compare_artefacts", "common.validate_contract", "requirements.validate",
    "architecture.assess_dependencies", "design.validate", "quality.validate_traceability",
    "testing.assess_coverage", "knowledge.aggregate", "delivery.resolve_dependencies",
})
ACTIVE = ("claimed", "running", "uncertain")
STATES = (*ACTIVE, "queued", "completed", "compensated", "exhausted")
ACTIONS = {
    "uncertain": "Hold work. Reconcile the previous execution with an independent receipt.",
    "exhausted": "Escalate to David for a revised plan.",
    "denied": "Review the scoped permission with the owner.",
    "dependency": "Check predecessor acceptance and read authority.",
    "overlap": "Review the current owner and release evidence.",
    "capacity": "Refresh host capacity and check approved limits.",
    "expired": "Request a fresh claim after reviewing the expired reservation.",
    "waiting": "Wait for the next scheduling pass.",
}
RANK = {name: i for i, name in enumerate(ACTIONS)}
FIELDS = {"id", "actor", "instance", "skill", "input_sha256", "priority", "dependencies",
          "files_to_modify", "resources", "interfaces", "worktree", "references", "compensation"}


def _exact(data, fields):
    if type(data) is not dict or set(data) != set(fields):
        raise ValueError("contract_fields")


def _valid(pattern, value):
    if not isinstance(value, str) or not pattern.fullmatch(value) or SECRET.search(value.encode()):
        raise ValueError("contract_identifier")


def _check_plan(plan):
    _exact(plan, ("version", "project", "workflow", "owner", "capacity", "tasks"))
    if (plan["version"] != VERSION or plan["owner"] != "delivery"
            or type(plan["tasks"]) is not list or not 1 <= len(plan["tasks"]) <= 256):
        raise ValueError("plan_contract")
    _valid(PROJECT, plan["project"])
    _valid(IDENT, plan["workflow"])
    for task in plan["tasks"]:
        _exact(task, FIELDS)
        for key in ("id", "actor", "instance"):
            _valid(IDENT, task[key])
        _valid(HASH, task["input_sha256"])
        if (task["priority"] not in ("P0", "P1", "P2", "P3") or task["skill"] not in SKILLS
                or task["compensation"] not in ("none", "verified_rollback")
                or type(task["references"]) is not list or len(task["references"]) > 16):
            raise ValueError("task_contract")
        for ref in task["references"]:
            _exact(ref, ("project", "workflow", "task", "instance", "sha256"))
            _valid(PROJECT, ref["project"])
            _valid(HASH, ref["sha256"])
            for key in ("workflow", "task", "instance"):
                _valid(IDENT, ref[key])
    plan_waves(plan["tasks"], plan["capacity"])


def _agent(task):
    path = ROOT / "agents" / (task["actor"] + ".json")
    if path.is_symlink() or not path.is_file():
        raise ValueError("agent_unavailable")
    agent = json.loads(path.read_text())
    registry = resolve_agent_skill_subset(agent, ROOT)
    if (agent["id"] != task["actor"] or agent["status"] != "active" or registry.status != "resolved"
            or task["skill"] not in {s["id"] for s in registry.skills}):
        raise ValueError("capability_unavailable")
    return agent


@contextmanager
def _input_workspace(store, task, effect, slots):
    """Only the closed set of read-only skills may run with isolated scratch space.

    No plan-supplied path is a runtime workspace. The coordinator separately
    holds all declared scopes until the command completes or is reconciled.
    Runtime receipts remain in the shared store. Never persist input text here.
    """
    if task["skill"] not in SKILLS:
        raise ValueError("untrusted_skill")
    namespace, name = task["skill"].split(".")
    skill = json.loads((ROOT / "skills" / namespace / (name + ".json")).read_bytes())
    tools = skill["proposed_tool_sequence"]
    if (skill["id"] != task["skill"] or skill["execution_type"] != "non_generative"
            or len(tools) != 1 or [entry["tool_id"] for entry in skill["bindings"]] != tools
            or not re.fullmatch(r"[a-z_]+\.[a-z_]+", tools[0])):
        raise ValueError("unsafe_coordination_binding")
    group, tool = tools[0].split(".")
    manifest = json.loads((ROOT / "tools" / group / "manifests" / (tool + ".json")).read_bytes())
    if (manifest["id"] != tools[0] or manifest["side_effects"] != []
            or manifest["execution_type"] != "deterministic" or manifest["status"] != "active"):
        raise ValueError("unsafe_coordination_tool")
    with TemporaryDirectory(prefix="job-" + effect[:10] + "-", dir=store.database.parent) as scratch:
        yield WorkflowAdmission(str(Path(scratch).resolve(strict=True)), slots)


class Coordinator:
    """Host API. All callbacks are supplied by the trusted runtime, never by messages."""

    def __init__(self, store, plan, *, approved_digest, authorize, observe, verify, clock=time.time):
        self.store, self._plan, self.key = store, deepcopy(plan), approved_digest
        self.authorize, self.observe, self.verify, self.clock = authorize, observe, verify, clock
        _check_plan(self._plan)
        if digest(self._plan) != self.key or not self._allowed("plan", None):
            raise PermissionError("david_approval_required")
        self._tasks = {t["id"]: t for t in self._plan["tasks"]}
        for task in self._tasks.values():
            _agent(task)
        with self._transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS coordination_jobs(
                project TEXT, workflow TEXT, task TEXT, plan TEXT, scope TEXT, body TEXT,
                PRIMARY KEY(project,workflow,task))""")
            db.execute("""CREATE TABLE IF NOT EXISTS coordination_commands(
                plan TEXT, command TEXT, checksum TEXT, result TEXT, PRIMARY KEY(plan,command))""")
            db.execute("""CREATE TABLE IF NOT EXISTS coordination_receipts(
                receipt TEXT PRIMARY KEY, effect TEXT UNIQUE)""")
            existing = db.execute("SELECT plan FROM coordination_jobs WHERE project=? AND workflow=?",
                                  (plan["project"], plan["workflow"])).fetchall()
            if any(r["plan"] != self.key for r in existing):
                raise ValueError("workflow_plan_changed")
            for task in self._tasks.values():
                initial = dict(state="queued", revision=0, waits=0, attempts=0, until=0, effect=None)
                scope = {k: task[k] for k in ("files_to_modify", "worktree", "resources", "interfaces")}
                db.execute("INSERT OR IGNORE INTO coordination_jobs VALUES (?,?,?,?,?,?)",
                           (plan["project"], plan["workflow"], task["id"], self.key,
                            json.dumps(scope), json.dumps(initial)))

    @contextmanager
    def _transaction(self):
        with self.store._connection() as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def _scope_request(self, action, task, **extra):
        return deepcopy(dict(version=VERSION, action=action, project=self._plan["project"],
                             workflow=self._plan["workflow"], plan=self.key, owner="delivery",
                             task=task, **extra))

    def _allowed(self, action, task, **extra):
        return (digest(self._plan) == self.key
                and self.authorize(self._scope_request(action, task, **extra)) is True)

    def _references(self, task):
        return all(self._allowed("dependency", task, reference=ref)
                   and self.verify(self._scope_request("dependency", task, reference=ref)) is True
                   for ref in task["references"])

    def _event(self, db, task, job, reason, **details):
        row = dict(version=VERSION, plan=self.key, workflow_id=self._plan["workflow"],
                   workspace_id=self._plan["project"], task_id=task["id"], actor_id=task["actor"],
                   instance=task["instance"], correlation_id=digest([self.key, task["id"]]),
                   input_sha256=task["input_sha256"], at=int(self.clock()), reason=reason,
                   checkpoint=job, replay="transition_only", ai_assisted=False, **details)
        return enqueue_event(db, EVENT, self._plan["project"], row)["sequence"]

    def _save(self, db, task, job, reason, **details):
        job["revision"] += 1
        db.execute("UPDATE coordination_jobs SET body=? WHERE plan=? AND task=?",
                   (json.dumps(job), self.key, task["id"]))
        return self._event(db, task, job, reason, **details)

    def _jobs(self, db):
        return {r["task"]: json.loads(r["body"]) for r in db.execute(
            "SELECT task,body FROM coordination_jobs WHERE plan=?", (self.key,))}

    def _expire(self, db, now):
        for key, job in self._jobs(db).items():
            if job["state"] in ("claimed", "running") and job["until"] <= now:
                if not self._allowed("recover", self._tasks[key]):
                    continue
                running = job["state"] == "running"
                job.update(state="uncertain" if running else "queued", until=0)
                self._save(db, self._tasks[key], job, "uncertain" if running else "expired")

    def _capacity(self):
        obs = self.observe()
        _exact(obs, ("at", "slots"))
        if (type(obs["at"]) is not int or type(obs["slots"]) is not int
                or not 0 <= obs["slots"] <= 32 or not 0 <= int(self.clock()) - obs["at"] <= 30):
            return 0, None
        return min(obs["slots"], self._plan["capacity"], 8), dict(obs)

    def _occupancy(self, db):
        # A dormant plan's expired, unstarted reservation must not block another workflow.
        # Running jobs keep the scope quarantined until reconciled even after expiry.
        active = []
        for row in db.execute("SELECT scope,body FROM coordination_jobs"):
            job = json.loads(row["body"])
            if job["state"] in ACTIVE and (job["state"] != "claimed" or job["until"] > int(self.clock())):
                active.append(_scope(json.loads(row["scope"])))
        return active

    def _claim(self, db):
        jobs = self._jobs(db)
        occupied = self._occupancy(db)
        slots, observation = self._capacity()
        ordered = sorted((k for k in jobs if jobs[k]["state"] == "queued"),
                         key=lambda k: (self._tasks[k]["priority"], -jobs[k]["waits"], k))
        selected = None
        for key in ordered:
            task, job = self._tasks[key], jobs[key]
            if not self._allowed("claim", task):
                reason = "denied"
            elif any(jobs[d]["state"] != "completed" for d in task["dependencies"]) or not self._references(task):
                reason = "dependency"
            elif any(_scope_conflict(_scope(task), other) for other in occupied):
                reason = "overlap"
            elif len(occupied) >= slots:
                reason = "capacity"
            elif selected:
                reason = "waiting"
            else:
                _agent(task)
                selected = key
                job.update(state="claimed", until=int(self.clock()) + 120, waits=0)
                reason = "claimed"
            if reason != "claimed":
                job["waits"] += 1
            self._save(db, task, job, reason, observation=observation, limit=slots,
                       priority=task["priority"], permission=reason != "denied")
        return self._result(selected, jobs[selected] if selected else {"state": "waiting"})

    def _result(self, key, job):
        return dict(version=VERSION, plan=self.key, task=key, **job)

    def _record(self, db, cmd, result):
        db.execute("INSERT OR REPLACE INTO coordination_commands VALUES(?,?,?,?)",
                   (self.key, cmd["id"], digest(cmd), json.dumps(result)))
        return result

    def _reconcile(self, db, task, job, cmd):
        outcome = cmd["outcome"]
        _valid(HASH, cmd["receipt"])
        if (job["state"] != "uncertain" or outcome not in ("no_effect", "completed", "compensated")
                or (outcome == "compensated" and task["compensation"] != "verified_rollback")
                or self.verify(self._scope_request("reconcile", task, effect=job["effect"],
                                                   outcome=outcome, receipt=cmd["receipt"])) is not True):
            raise PermissionError("independent_receipt_required")
        try:
            db.execute("INSERT INTO coordination_receipts VALUES (?,?)", (cmd["receipt"], job["effect"]))
        except sqlite3.IntegrityError:
            raise PermissionError("duplicate_receipt") from None
        state = outcome
        if outcome == "no_effect":
            state = "queued" if job["attempts"] < 3 else "exhausted"
        job.update(state=state, until=0)
        self._save(db, task, job, state, receipt=cmd["receipt"], outcome=outcome,
                   escalation="delivery" if state == "exhausted" else None)
        return self._record(db, cmd, self._result(task["id"], job))

    def exchange(self, request, *, payload=None, permission_check=None):
        """Closed host message boundary. Never accept authority fields from the request."""
        correlation = None
        try:
            _exact(request, ("version", "kind", "id", "plan", "body"))
            _valid(IDENT, request["id"])
            if request["version"] != VERSION or request["plan"] != self.key:
                raise ValueError("protocol_mismatch")
            correlation = digest([self.key, request["kind"], request["id"]])
            if request["kind"] == "query":
                _exact(request["body"], ("task",))
                _valid(IDENT, request["body"]["task"])
                if payload is not None:
                    raise ValueError("unexpected_payload")
                result = self.query(request["body"]["task"])
            elif request["kind"] == "command":
                cmd = request["body"]
                if type(cmd) is not dict or cmd.get("id") != request["id"]:
                    raise ValueError("command_identity")
                result = self.command(cmd, payload=payload, permission_check=permission_check)
            else:
                raise ValueError("unsupported_message")
            return dict(version=VERSION, kind="result", correlation=correlation, result=result)
        except PermissionError:
            code = "access_denied"
        except (ValueError, TypeError, KeyError):
            code = "invalid_request"
        except (OSError, sqlite3.Error):
            code = "host_unavailable"
        return dict(version=VERSION, kind="exception", correlation=correlation, code=code)

    def command(self, command, *, payload=None, permission_check=None):
        cmd = deepcopy(command)
        op = cmd.get("op") if type(cmd) is dict else None
        if op not in ("claim", "start", "reconcile") or cmd.get("version") != VERSION:
            raise ValueError("command_contract")
        fields = {"version", "id", "op", "plan"}
        if op != "claim":
            fields.update(("task", "revision"))
        if op == "reconcile":
            fields.update(("outcome", "receipt"))
        _exact(cmd, fields)
        _valid(IDENT, cmd["id"])
        if cmd["plan"] != self.key or not self._allowed("plan", None):
            raise PermissionError("plan_denied")
        task = None
        if op != "claim":
            _valid(IDENT, cmd["task"])
            task = self._tasks.get(cmd["task"])
            if task is None or type(cmd["revision"]) is not int:
                raise ValueError("unknown_task_or_revision")
        if op != "start" and payload is not None:
            raise ValueError("unexpected_payload")
        if op == "start":
            payload = deepcopy(payload)
            if (digest(payload) != task["input_sha256"] or not callable(permission_check)
                    or getattr(permission_check, "_rig_principal", None) != task["actor"]):
                raise PermissionError("input_or_principal")
        with self._transaction() as db:
            self._expire(db, int(self.clock()))
            old = db.execute("SELECT * FROM coordination_commands WHERE plan=? AND command=?",
                             (self.key, cmd["id"])).fetchone()
            if old:
                if old["checksum"] != digest(cmd):
                    raise ValueError("idempotency_conflict")
                result = json.loads(old["result"])
                if result["task"] and not self._allowed("query", self._tasks[result["task"]]):
                    raise PermissionError("query_denied")
                return result
            if op == "claim":
                return self._record(db, cmd, self._claim(db))
            job = self._jobs(db)[task["id"]]
            if job["revision"] != cmd["revision"]:
                return self._record(db, cmd, self._result(task["id"], dict(state="stale")))
            if not self._allowed(op, task, command=cmd):
                self._event(db, task, job, "denied", permission=False)
                return self._record(db, cmd, self._result(task["id"], dict(state="denied")))
            if op == "reconcile":
                return self._reconcile(db, task, job, cmd)
            if job["state"] != "claimed":
                raise ValueError("claim_required")
            agent = _agent(task)
            slots, obs = self._capacity()
            at_capacity = len(self._occupancy(db)) > slots
            if at_capacity or not self._references(task) or job["until"] <= int(self.clock()):
                reason = "capacity" if at_capacity else "dependency"
                if job["until"] <= int(self.clock()):
                    reason = "expired"
                job.update(state="queued", until=0)
                self._save(db, task, job, reason, observation=obs)
                return self._record(db, cmd, self._result(task["id"], job))
            job.update(state="running", attempts=job["attempts"] + 1, until=int(self.clock()) + 120,
                       effect=digest([self.key, task["id"], job["revision"]]))
            self._save(db, task, job, "running", observation=obs, permission=True)
            self._record(db, cmd, self._result(task["id"], job))
        # No database lock across execution. Loss of the process leaves a durable running checkpoint.
        try:
            with _input_workspace(self.store, task, job["effect"], slots) as admission:
                outcome = execute_registered_skill(
                    agent, task["skill"], payload, workflow_id=self._plan["workflow"],
                    permission_check=permission_check, state_store=self.store, admission=admission,
                    idempotency_key=job["effect"], max_attempts=1, time_limit_seconds=90)
            success = outcome.get("status") == "success"
            evidence = digest(outcome)
            execution_id = outcome.get("execution_id")
            _valid(IDENT, execution_id)
        except Exception:
            success, evidence, execution_id = False, None, None
        with self._transaction() as db:
            latest = self._jobs(db)[task["id"]]
            if latest["revision"] != job["revision"]:
                return self._result(task["id"], latest)
            state = "completed" if success and int(self.clock()) < job["until"] else "uncertain"
            job.update(state=state, until=0)
            self._save(db, task, job, state, evidence=evidence, execution_id=execution_id,
                       escalation="human" if state == "uncertain" else None)
            return self._record(db, cmd, self._result(task["id"], job))

    def recover(self):
        """Trusted supervisor pass. Expired in-flight work remains quarantined."""
        if not self._allowed("plan", None):
            raise PermissionError("plan_denied")
        with self._transaction() as db:
            self._expire(db, int(self.clock()))

    def query(self, key):
        task = self._tasks.get(key)
        if not task or not self._allowed("plan", None) or not self._allowed("query", task):
            raise PermissionError("query_denied")
        with self.store._connection() as db:
            db.execute("PRAGMA query_only=ON")
            return self._result(key, self._jobs(db)[key])

    def handover(self, key, instance, reference, reader):
        task = self._tasks.get(key)
        ref = deepcopy(reference)
        def allowed():
            return (task and instance == task["instance"] and ref in task["references"]
                    and self._allowed("plan", None) and self._allowed("read", task, reference=ref)
                    and self.verify(self._scope_request("dependency", task, reference=ref)) is True)
        if not allowed():
            raise PermissionError("read_denied")
        raw = reader(deepcopy(ref))
        if (type(raw) is not bytes or len(raw) > 1024 or sha256(raw).hexdigest() != ref["sha256"]
                or SECRET.search(raw) or SENSITIVE.search(raw) or not allowed()):
            raise PermissionError("read_denied")
        excerpt = raw.decode("utf-8")
        with self._transaction() as db:
            self._event(db, task, self._jobs(db)[key], "handover", reference=digest(ref))
        return dict(version=VERSION, recipient=instance, reference=ref, excerpt=excerpt)


def _events(database, project, *, task=None, workflow=None, limit=201):
    _valid(PROJECT, project)
    if task is not None:
        _valid(IDENT, task)
    if workflow is not None:
        _valid(IDENT, workflow)
    with closing(sqlite3.connect(Path(database).as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        rows = db.execute("""SELECT sequence,event_json,body FROM event_outbox
            LEFT JOIN events ON events.seq=event_outbox.sequence
            WHERE json_extract(event_json,'$.event_type')=?
            AND json_extract(event_json,'$.project_id')=?
            AND (? IS NULL OR json_extract(event_json,'$.workflow_id')=?)
            AND (? IS NULL OR json_extract(event_json,'$.task_id')=?)
            ORDER BY sequence DESC LIMIT ?""", (EVENT, project, workflow, workflow, task, task, limit))
        for sequence, body, mirror in rows:
            if body != mirror:
                raise ValueError("outbox_mismatch")
            e = json.loads(body)
            p = e["payload"]
            job = p["checkpoint"]
            for key in ("workflow_id", "task_id", "actor_id", "instance"):
                _valid(IDENT, p[key])
            _valid(HASH, p["plan"])
            if (p["version"] != VERSION or p["workspace_id"] != project or e["sequence"] != sequence
                    or e["correlation_id"] != digest([p["plan"], p["task_id"]])
                    or any(e[k] != p[k] for k in ("task_id", "workflow_id", "actor_id", "workspace_id"))
                    or job["state"] not in STATES or p["reason"] not in (*STATES, *ACTIONS, "handover")
                    or any(type(job[k]) is not int or job[k] < 0 for k in ("revision", "waits", "attempts", "until"))
                    or type(p["at"]) is not int):
                raise ValueError("invalid_transition")
            yield sequence, p


def replay(database, project, workflow, task):
    """Check and replay ordered task checkpoints. Never re-run observations or effects."""
    history = list(_events(database, project, task=task, workflow=workflow, limit=10001))
    if not history or len(history) > 10000:
        raise ValueError("incomplete_history")
    transitions = {"queued": {"queued", "claimed"}, "claimed": {"queued", "running"},
                   "running": {"completed", "uncertain"},
                   "uncertain": {"queued", "completed", "exhausted", "compensated"}}
    revision, state, plan = 0, "queued", history[0][1]["plan"]
    result = []
    for sequence, p in reversed(history):
        job = p["checkpoint"]
        if (plan != p["plan"] or (job["revision"], job["state"]) != (revision, state)
                and (job["revision"] != revision + 1 or job["state"] not in transitions.get(state, ()))):
            raise ValueError("incomplete_history")
        revision, state = job["revision"], job["state"]
        result.append(dict(sequence=sequence, revision=revision, state=state, reason=p["reason"],
                           attempts=job["attempts"], waits=job["waits"], observed_at=p["at"]))
    return dict(version=VERSION, project=project, workflow=workflow, task=task, plan=plan,
                history=result, external_observations="recorded_only", effects="never_replayed")


def intelligence(database, project, now=None):
    """Khwarizmi's deterministic, read-only summary. No command, raw payload or usage data."""
    now = int(time.time()) if now is None else now
    unknown = dict(version=VERSION, status="unknown", source="event_outbox", signals=[], observed=None)
    try:
        events = list(_events(database, project))
        if not events or any(p["at"] > now for _, p in events):
            return unknown
        latest = {}
        history = []
        totals = {}
        for sequence, p in events[:200]:
            key = p["reason"]
            totals[key] = totals.get(key, 0) + 1
            history.append(dict(record=str(sequence), workflow=p["workflow_id"], task=p["task_id"],
                                instance=p["instance"], actor=p["actor_id"], observed_at=p["at"],
                                state=p["checkpoint"]["state"], reason=key, policy=VERSION,
                                permission=p.get("permission") if type(p.get("permission")) is bool else None,
                                escalation=p.get("escalation") if p.get("escalation") in ("delivery","human") else None,
                                ai_assisted=p.get("ai_assisted") is True, revision=p["checkpoint"]["revision"],
                                source="event_outbox", replay="read_only"))
        bottlenecks = [dict(reason=reason, count=totals[reason], action=ACTIONS[reason])
                       for reason in sorted(totals, key=lambda k: (-totals[k], RANK.get(k,99), k))
                       if reason in ACTIONS]
        for seq, p in events[:200]:
            if p["reason"] == "handover":
                continue
            job = p["checkpoint"]
            reason = p["reason"]
            if job["state"] in ("running", "claimed") and job["until"] <= now:
                reason = "uncertain" if job["state"] == "running" else "expired"
            elif job["state"] in ("uncertain", "exhausted"):
                reason = job["state"]
            latest.setdefault((p["workflow_id"], p["task_id"]), dict(
                sequence=seq, workflow=p["workflow_id"], task=p["task_id"], owner=p["actor_id"],
                instance=p["instance"], observed_at=p["at"], revision=job["revision"],
                state=job["state"], reason=reason, waits=job["waits"], attempts=job["attempts"],
                freshness="stale" if now - p["at"] > 86400 else "current",
                action=ACTIONS.get(reason, "Review the source event.")))
        ranked = sorted(latest.values(), key=lambda s: (
            RANK.get(s["reason"], 99), -s["waits"], s["workflow"], s["task"]))
        return dict(version=VERSION, status="stale" if now - events[0][1]["at"] > 86400 else "current",
                    source="event_outbox", signals=ranked, history=history, bottlenecks=bottlenecks, observed=min(200, len(events)),
                    truncated=len(events) > 200, attention=sum(s["reason"] in RANK for s in ranked))
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error):
        return unknown


def exercise():
    """Temporary host rehearsal with a fixed local comparison and no privileged grants."""
    from tempfile import TemporaryDirectory
    from engine.permissions import PermissionDecision
    from engine.state import ExecutionStateStore

    payload = {"left": {"schema_version": 1}, "right": {"schema_version": 1}}
    task = dict(id="compare", actor="quality", instance="quality-fixture",
                skill="common.compare_artefacts", input_sha256=digest(payload), priority="P1",
                dependencies=[], files_to_modify=["fixture/result.json"], resources=[],
                interfaces=[], worktree=[], references=[], compensation="none")
    plan = dict(version=VERSION, project="fixture", owner="delivery", workflow="readiness",
                capacity=1, tasks=[task])

    def authorize(q):
        return (q["plan"] == digest(plan) and q["project"] == "fixture" and q["workflow"] == "readiness"
                and (q["action"] == "plan" or (q["task"] == task and q["action"] in {"claim", "start", "query"})))

    def deny_privilege(request):
        return PermissionDecision(False, "fixture_no_grants")

    deny_privilege._rig_principal = "quality"
    with TemporaryDirectory(prefix="rig31-host-") as folder:
        store = ExecutionStateStore(Path(folder).resolve() / "rig.db")
        host = Coordinator(store, plan, approved_digest=digest(plan), authorize=authorize,
                           observe=lambda: dict(at=int(time.time()), slots=1), verify=lambda q: False)
        base = dict(version=VERSION, plan=host.key)
        claim = host.command(dict(base, id="reserve", op="claim"))
        command = dict(base, id="check", op="start", task="compare", revision=claim["revision"])
        first = host.command(command, payload=payload, permission_check=deny_privilege)
        duplicate = host.command(command, payload=payload, permission_check=deny_privilege)
        history = replay(store.database, "fixture", "readiness", "compare")
        if (first["state"] != "completed" or first != duplicate
                or [r["state"] for r in history["history"]] != ["claimed", "running", "completed"]):
            raise RuntimeError("coordination_rehearsal_failed")
        return dict(status="fixture_passed", history=history, grants_issued=False,
                    independent_acceptance="pending", attempts=first["attempts"])


def main():
    from engine.foundation import discover
    parser = argparse.ArgumentParser(description="Local operator review of coordination evidence")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--project")
    mode.add_argument("--exercise", action="store_true")
    parser.add_argument("--workflow")
    parser.add_argument("--task")
    args = parser.parse_args()
    if args.exercise:
        if args.workflow or args.task:
            parser.error("The isolated exercise has a fixed task and workflow.")
        print(json.dumps(exercise(), indent=2))
        return
    if args.project not in {m["id"] for _, m in discover(ROOT)} or bool(args.task) != bool(args.workflow):
        parser.error("Use a registered project and specify both workflow and task for a replay.")
    database = shared_state_database(ROOT)
    if args.task:
        try:
            report = replay(database, args.project, args.workflow, args.task)
        except (ValueError, KeyError, TypeError, OSError, sqlite3.Error):
            parser.error("Task history is unavailable or incomplete.")
    else:
        report = intelligence(database, args.project)
    print(json.dumps(report, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()

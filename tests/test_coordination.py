from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
import json
import pytest

from engine import coordination as c
from engine.state import ExecutionStateStore

INPUT = {"left": {"id": 7}, "right": {"id": 7}}
TEXT = b"Contract v1 accepted"
REF = dict(project="beta", workflow="review", task="T-2", instance="quality-1",
           sha256=sha256(TEXT).hexdigest())


def task(key, **kw):
    return dict(id=key, actor="delivery", instance="david-1", skill="common.compare_artefacts",
                priority="P1", dependencies=[], input_sha256=c.digest(INPUT),
                files_to_modify=["src/" + key], resources=[], interfaces=[], worktree=[],
                references=[], compensation="none") | kw


def plan(*tasks, **kw):
    return dict(owner="delivery", workflow="release-1", project="alpha", capacity=2,
                version=c.VERSION, tasks=list(tasks) or [task("A")]) | kw


def check(request):
    raise AssertionError("Unexpected privileged tool")


check._rig_principal = "delivery"


@pytest.fixture
def host(tmp_path):
    clock = [2000]
    store = ExecutionStateStore(tmp_path / "rig.db")
    def create(p=None, **kw):
        p = p or plan()
        settings = dict(clock=lambda: clock[0], authorize=lambda q: True, observe=lambda: dict(at=clock[0], slots=2),
                        verify=lambda q: False, approved_digest=c.digest(p)) | kw
        return c.Coordinator(store, p, **settings)
    return create, store, clock


def cmd(co, name, op="claim", **kw):
    return dict(version=c.VERSION, plan=co.key, id=name, op=op, **kw)


def start(co, job, **kw):
    return co.command(cmd(co, "go-" + str(job["revision"]), "start", task=job["task"], revision=job["revision"]),
                      **(dict(payload=INPUT, permission_check=check) | kw))


def test_contract_compatibility_david_scope_and_dependency_order(host):
    create, _, _ = host
    for p in (plan(version="v2"), plan(owner="development"), plan(task("A", dependencies=["A"])),
              plan(task("A", skill="release.promote_local")), plan(task("A", actor="missing")),
              plan(task("A", skill="testing.assess_coverage")), plan(task("A", files_to_modify=["../a"]))):
        with pytest.raises(ValueError):
            create(p)
    with pytest.raises(PermissionError):
        create(approved_digest="a" * 64)
    co = create(plan(task("A", dependencies=["Z"], priority="P0"), task("Z")))
    claimed = co.command(cmd(co, "one"))
    assert claimed["task"] == "Z"
    assert start(co, claimed)["state"] == "completed"
    assert co.command(cmd(co, "two"))["task"] == "A"


def test_durable_claim_overlap_capacity_and_fairness(host):
    create, store, clock = host
    p = plan(task("B", files_to_modify=["src/a/path"]), task("A"), task("C"), task("D"))
    co = create(p)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda key: co.command(cmd(co, key)), ("one", "two")))
    assert {r["task"] for r in results} == {"A", "C"}
    assert create(p).command(cmd(co, "third"))["state"] == "waiting"
    assert create(p).query("B")["waits"] == 3
    signals = c.intelligence(store.database, "alpha", clock[0])["signals"]
    assert [(s["task"], s["reason"]) for s in signals[:2]] == [("B", "overlap"), ("D", "capacity")]
    clock[0] += 121
    assert co.command(cmd(co, "next"))["task"] == "B"
    assert co.query("A")["state"] == "queued"
    stale = create(plan(workflow="two"), observe=lambda: dict(at=clock[0] - 31, slots=2))
    assert stale.command(cmd(stale, "stale"))["state"] == "waiting"


def test_unauthorised_event_and_revocation_before_dispatch(host):
    create, store, clock = host
    revoked = set()
    co = create(authorize=lambda q: q["action"] not in revoked)
    with pytest.raises(ValueError):
        co.command(cmd(co, "one", "coordination.transition"))
    with pytest.raises(ValueError):
        co.command(cmd(co, "one", principal="quality"))
    claimed = co.command(cmd(co, "one"))
    revoked.add("start")
    assert start(co, claimed)["state"] == "denied"
    assert co.query("A")["attempts"] == 0
    assert c.intelligence(store.database, "alpha", clock[0])["signals"][0]["reason"] == "denied"
    revoked.add("query")
    with pytest.raises(PermissionError):
        co.command(cmd(co, "one"))


def test_crash_replay_expiry_unknown_and_no_retry_without_evidence(host, monkeypatch):
    create, store, clock = host
    co = create()
    claimed = co.command(cmd(co, "one"))
    def crash(*args, **kw):
        raise SystemExit()
    monkeypatch.setattr(c, "execute_registered_skill", crash)
    with pytest.raises(SystemExit):
        start(co, claimed)
    clock[0] += 121
    co = create()
    assert co.query("A")["state"] == "running"
    co.recover()
    unknown = co.query("A")
    assert unknown["state"] == "uncertain" and unknown["attempts"] == 1
    assert co.command(cmd(co, "next"))["state"] == "waiting"
    reconcile = cmd(co, "resolution", "reconcile", task="A", revision=unknown["revision"],
                    outcome="no_effect", receipt="a" * 64)
    with pytest.raises(PermissionError):
        co.command(reconcile)
    co = create(verify=lambda q: q["effect"] == unknown["effect"] and q["receipt"] == "a" * 64)
    assert co.command(reconcile)["state"] == "queued"
    assert co.command(cmd(co, "again"))["task"] == "A"
    history = c.replay(store.database, "alpha", "release-1", "A")
    assert [h["state"] for h in history["history"]] == ["claimed","running","uncertain","queued","claimed"]
    assert history["effects"] == "never_replayed"
    assert c.replay(store.database, "alpha", "release-1", "A") == history


def test_compensation_receipt_is_idempotent_and_terminal(host, monkeypatch):
    create, _, _ = host
    co = create(plan(task("A", compensation="verified_rollback")), verify=lambda q: q["outcome"] == "compensated")
    monkeypatch.setattr(c, "execute_registered_skill", lambda *a, **kw: {"status": "failed"})
    failed = start(co, co.command(cmd(co, "one")))
    resolved = cmd(co, "receipt", "reconcile", task="A", revision=failed["revision"],
                   outcome="compensated", receipt="b" * 64)
    assert co.command(resolved)["state"] == "compensated"
    assert co.command(resolved) == co.query("A")
    assert co.command(cmd(co, "again"))["state"] == "waiting"
    with pytest.raises(ValueError, match="idempotency"):
        co.command(resolved | {"receipt": "e" * 64})


def test_project_reference_requires_exact_recipient_digest_and_revocable_read(host):
    create, store, _ = host
    authority = [True]
    co = create(plan(task("A", references=[REF])), verify=lambda q: authority[0])
    assert co.handover("A", "david-1", REF, lambda ref: TEXT)["excerpt"] == TEXT.decode()
    for actor, ref, raw in (("eve", REF, TEXT), ("david-1", REF | {"project": "alpha"}, TEXT),
                            ("david-1", REF, TEXT + b"x")):
        with pytest.raises(PermissionError):
            co.handover("A", actor, ref, lambda r: raw)
    def revoke(ref):
        authority[0] = False
        return TEXT
    with pytest.raises(PermissionError):
        co.handover("A", "david-1", REF, revoke)
    secret = b"password=example"
    ref = REF | {"sha256": sha256(secret).hexdigest()}
    co = create(plan(task("A", references=[ref]), workflow="other"), verify=lambda q: True)
    with pytest.raises(PermissionError):
        co.handover("A", "david-1", ref, lambda r: secret)
    assert TEXT not in store.database.read_bytes()


def test_signals_use_outbox_project_freshness_and_deterministic_order(host):
    create, store, clock = host
    co = create(plan(task("B"), task("A")), observe=lambda: dict(at=clock[0], slots=0))
    assert c.intelligence(store.database, "alpha", clock[0])["status"] == "unknown"
    co.command(cmd(co, "one"))
    assert c.intelligence(store.database, "beta", clock[0])["signals"] == []
    projected = c.intelligence(store.database, "alpha", clock[0])
    assert [r["task"] for r in projected["signals"]] == ["A", "B"]
    assert projected["status"] == "current" and projected["attention"] == 2
    assert "token" not in json.dumps(projected).lower()
    assert c.intelligence(store.database, "alpha", clock[0] + 86401)["status"] == "stale"


def test_skill_dispatch_checks_principal_input_and_cannot_repeat(host):
    create, store, _ = host
    co = create()
    job = co.command(cmd(co, "one"))
    with pytest.raises(PermissionError):
        start(co, job, payload={})
    with pytest.raises(PermissionError):
        start(co, job, permission_check=lambda r: True)
    done = start(co, job)
    assert done["state"] == "completed"
    assert start(create(), job) == done
    assert co.query("A")["attempts"] == 1
    assert co.command(cmd(co, "late", "start", task="A", revision=job["revision"]),
                      payload=INPUT, permission_check=check)["state"] == "stale"
    assert len(c.replay(store.database, "alpha", "release-1", "A")["history"]) == 3


def test_cross_project_dependency_checked_at_claim_and_start(host):
    create, _, _ = host
    authority = [False]
    co = create(plan(task("A", references=[REF])), verify=lambda q: authority[0])
    assert co.command(cmd(co, "one"))["state"] == "waiting"
    authority[0] = True
    claimed = co.command(cmd(co, "two"))
    authority[0] = False
    assert start(co, claimed)["state"] == "queued"
    assert co.query("A")["attempts"] == 0


def test_exchange_compatibility_and_exception_correlation(host):
    create, _, _ = host
    co = create()
    command = cmd(co, "reserve")
    request = dict(version=c.VERSION, kind="command", plan=co.key, id="reserve", body=command)
    reply = co.exchange(request)
    assert reply["kind"] == "result" and co.exchange(request) == reply
    query = request | {"kind": "query", "body": {"task": "A"}}
    assert co.exchange(query)["result"] == reply["result"]
    for invalid in (query | {"kind": "event"}, request | {"id": "guess"}, query | {"role": "quality"},
                    query | {"version": "v2"}, query | {"body": {"task": "A", "secret": 0}}):
        response = co.exchange(invalid)
        assert response["kind"] == "exception" and response["code"] == "invalid_request"
    rejected = co.exchange(query | {"body": {"task": "unknown"}})
    assert rejected["code"] == "access_denied" and rejected["correlation"] == co.exchange(query)["correlation"]


def test_expired_foreign_reservation_releases_scope_but_late_worker_cannot_start(host):
    create, _, clock = host
    first = create()
    second = create(plan(workflow="other"))
    reservation = first.command(cmd(first, "claim"))
    assert second.command(cmd(second, "claim"))["state"] == "waiting"
    clock[0] += 120
    assert second.command(cmd(second, "again"))["state"] == "claimed"
    assert start(first, reservation)["state"] == "stale"
    assert first.query("A")["attempts"] == 0


def test_three_distinct_receipts_exhaust_budget_and_cannot_be_reused(host, monkeypatch):
    create, _, _ = host
    co = create(verify=lambda q: True)
    monkeypatch.setattr(c, "execute_registered_skill", lambda *a, **kw: {"status": "failed"})
    for i in range(3):
        attempted = start(co, co.command(cmd(co, "claim-" + str(i))))
        assert attempted["attempts"] == i + 1 and attempted["state"] == "uncertain"
        receipt = cmd(co, "resolve-" + str(i), "reconcile", task="A", revision=attempted["revision"],
                      outcome="no_effect", receipt=c.digest(i))
        if i:
            with pytest.raises(PermissionError, match="duplicate_receipt"):
                co.command(receipt | {"receipt": c.digest(i - 1)})
        assert co.command(receipt)["state"] == ("queued" if i < 2 else "exhausted")
    assert co.command(cmd(co, "fourth"))["state"] == "waiting"


def test_scoped_projection_rejects_corrupt_outbox_and_never_copies_payload(host):
    create, store, clock = host
    co = create()
    co.command(cmd(co, "claim"))
    with store._connection() as db:
        db.execute("UPDATE events SET body = '{}' WHERE seq=1")
    assert c.intelligence(store.database, "alpha", clock[0])["status"] == "unknown"
    with pytest.raises(ValueError, match="outbox_mismatch"):
        c.replay(store.database, "alpha", "release-1", "A")


def test_exercise_uses_private_registered_skill_and_one_dispatch():
    result = c.exercise()
    assert result["status"] == "fixture_passed" and result["attempts"] == 1
    assert result["independent_acceptance"] == "pending" and not result["grants_issued"]

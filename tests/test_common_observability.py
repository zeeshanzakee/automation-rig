from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from engine.monitor import create_app
from engine.observability import central_observability
from engine.runtime_paths import shared_state_database
from engine.state import ExecutionStateStore
from engine.usage import UsageLedger


class TestCommonObservability(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / "repo"
        self.root.mkdir()
        self.env = patch.dict(os.environ, {"AUTOMATION_RIG_STATE_DIR": str(self.root.parent / "runtime")})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.database = shared_state_database(self.root)

    def event(self, attempt, status, **kwargs):
        data = {"attempt_id": attempt, "execution_id": "execution", "provider": "provider-private",
                "model": "model-private", "task_id": "task", "workflow_id": "workflow",
                "workspace_id": "rig-build", "status": status, "agent_id": "mary",
                "operation": "interpret", "billing_type": "metered"}
        data.update(kwargs)
        return UsageLedger(self.database).record(data)

    def test_actual_usage_grouped_without_double_count_or_currency_mix(self):
        self.event("a", "started")
        self.event("a", "succeeded", input_tokens=10, output_tokens=5, cached_tokens=3,
                   reasoning_tokens=2, cost_amount="0.01", cost_currency="USD")
        result = self.event("a", "succeeded", input_tokens=10, output_tokens=5, cached_tokens=3,
                            reasoning_tokens=2, cost_amount="0.01", cost_currency="USD")
        self.assertEqual(result["status"], "deduplicated")
        self.event("b", "started", agent_id="idris")
        self.event("b", "failed", agent_id="idris", input_tokens=5, output_tokens=0,
                   cost_amount="1.20", cost_currency="AUD")
        view = central_observability(self.root)
        overall = view["overall"]
        self.assertEqual(overall["attempts"], 2)
        self.assertEqual(overall["metrics"]["input_tokens"]["known_total"], 15)
        self.assertEqual(overall["metrics"]["output_tokens"]["known_total"], 5)
        self.assertEqual(overall["metrics"]["cached_tokens"]["known_total"], 3)
        self.assertEqual(overall["metrics"]["reasoning_tokens"]["known_total"], 2)
        self.assertEqual(overall["cost_by_currency"], {"USD": {"known_amount": "0.01", "known_attempts": 1},
                                                       "AUD": {"known_amount": "1.20", "known_attempts": 1}})
        self.assertEqual(view["daily"][0]["agents"]["mary"]["succeeded"], 1)
        self.assertEqual(view["daily"][0]["agents"]["idris"]["failed"], 1)

    def test_incomplete_conflicting_and_unattributed_attempts(self):
        self.event("pending", "started", agent_id=None, input_tokens=999,
                   local_payload_bytes=400, local_token_estimate=100,
                   local_estimate_method="canonical_json_utf8_bytes_div4_ceil")
        self.event("conflict", "started")
        self.event("conflict", "succeeded", input_tokens=50)
        self.event("conflict", "failed", input_tokens=60)
        self.event("subscription", "succeeded", agent_id=None, billing_type="subscription",
                   input_tokens=None, output_tokens=7, cost_amount="9", cost_currency="USD")
        self.event("changed", "started")
        self.event("changed", "failed", agent_id="david")
        view = central_observability(self.root)
        a = view["overall"]
        self.assertEqual(view["conflicting_attempts"], 2)
        self.assertEqual(a["attempts"], 2)
        self.assertEqual(a["incomplete"], 1)
        self.assertEqual(a["unpaired_terminal"], 1)
        self.assertIsNone(a["metrics"]["input_tokens"]["known_total"])
        self.assertEqual(a["metrics"]["input_tokens"]["unknown_attempts"], 2)
        self.assertEqual(a["metrics"]["output_tokens"]["known_total"], 7)
        self.assertEqual(a["unknown_cost_attempts"], 2)
        self.assertEqual(a["cost_by_currency"], {})
        self.assertEqual(set(view["daily"][0]["agents"]), {"unattributed"})

    def test_projection_denies_corrupt_or_unregistered_accounting(self):
        self.event("one", "succeeded", input_tokens=3, fallback_reason="raw private data")
        store = ExecutionStateStore(self.database)
        store.record_event("usage.token_accounting", {"input_tokens": 99999, "secret": "private"})
        report = central_observability(self.root)
        self.assertEqual(report["overall"]["metrics"]["input_tokens"]["known_total"], 3)
        encoded = json.dumps(report)
        for secret in ("provider-private", "model-private", "raw private data", "99999"):
            self.assertNotIn(secret, encoded)
        from contextlib import closing
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("UPDATE usage_event_keys SET payload_json='{}'")
            db.commit()
        with self.assertRaisesRegex(ValueError, "usage_identity_invalid"):
            central_observability(self.root)
        self.assertEqual(TestClient(create_app(self.root)).get("/api/observability").status_code, 503)

    def test_central_endpoint_never_exposed_in_workspace(self):
        central = TestClient(create_app(self.root))
        workspace = TestClient(create_app(self.root, scope="rig-build"))
        self.assertFalse(self.database.exists())
        self.assertEqual(central.get("/api/observability").json()["usage_status"], "unavailable")
        self.assertFalse(self.database.exists())
        self.assertEqual(workspace.get("/api/observability").status_code, 404)
        self.event("one", "succeeded", input_tokens=3)
        self.assertEqual(central.get("/api/observability").json()["overall"]["attempts"], 1)
        scoped = json.dumps(workspace.get("/api/snapshot").json())
        self.assertNotIn("input_tokens", scoped)
        self.assertNotIn("usage.token_accounting", scoped)
        self.assertEqual(central.get("/api/observability?days=32").status_code, 400)

    def test_execution_and_evidence_inventory_is_not_acceptance(self):
        store = ExecutionStateStore(self.database)
        store.begin_execution("secret-idempotency", {"task_id": "task", "prompt": "private prompt"}, {"tools":"1"})
        backlog = self.root / "rig-build/backlog.json"
        backlog.parent.mkdir()
        backlog.write_text(json.dumps({"items":[
            {"id":"one","status":"verified","evidence_ref":"missing.json"},
            {"id":"two","status":"verified","title":"private title"},
            {"id":"three","status":"proposed"}]}), encoding="utf-8")
        before = backlog.read_bytes()
        view = central_observability(self.root)
        self.assertEqual(view["execution_counts"]["pending"], 1)
        self.assertEqual(view["evidence_inventory"], {"status":"declared_only","leaf_tasks":3,
            "declared_verified":2,"with_evidence_reference":1,"verified_without_reference":1})
        for text in ("secret-idempotency","private prompt","missing.json","private title"):
            self.assertNotIn(text, json.dumps(view))
        self.assertEqual(backlog.read_bytes(), before)

    def test_date_window_and_read_only_snapshot(self):
        self.event("old", "succeeded", input_tokens=7)
        from contextlib import closing
        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute("SELECT sequence,event_json FROM event_outbox").fetchone()
            e = json.loads(row[1])
            e["timestamp"] = (datetime.now(timezone.utc)-timedelta(days=2)).isoformat()
            raw=json.dumps(e,sort_keys=True,separators=(",",":"))
            db.execute("UPDATE event_outbox SET event_json=? WHERE sequence=?", (raw,row[0]))
            db.execute("UPDATE events SET body=? WHERE seq=?", (raw,row[0]))
            db.commit()
        self.event("today", "succeeded", input_tokens=10)
        before = central_observability(self.root,days=1)
        self.assertEqual(before["overall"]["metrics"]["input_tokens"]["known_total"],10)
        self.assertEqual(central_observability(self.root,days=3)["overall"]["metrics"]["input_tokens"]["known_total"],17)
        self.assertEqual(central_observability(self.root,days=1),before)
        with self.assertRaisesRegex(ValueError,"days_invalid"):
            central_observability(self.root,days=0)

    def test_daily_export_deduplicates_unknowns_and_preserves_currency(self):
        import csv
        import io
        from engine.usage_report import daily_report, write_csv
        stream = io.StringIO()
        write_csv(daily_report(self.root), stream)
        self.assertEqual(list(csv.DictReader(io.StringIO(stream.getvalue())))[0]["usage_status"], "unavailable")
        self.event("a", "started")
        for _ in range(2):
            self.event("a", "succeeded", input_tokens=5, output_tokens=0, cost_amount="1.21", cost_currency="AUD")
        self.event("b", "started", agent_id="noah")
        self.event("c", "started")
        self.event("c", "failed", cost_amount="0.29", cost_currency="USD")
        all_rows = daily_report(self.root)["rows"]
        overall, mary, noah = all_rows
        self.assertEqual(overall["attempts"], 3)
        self.assertEqual(mary["output_tokens_known"], 0)
        self.assertEqual(mary["input_tokens_missing"], 1)
        self.assertEqual(mary["cost_by_currency"]["AUD"]["known_amount"], "1.21")
        self.assertEqual(set(mary["cost_by_currency"]), {"AUD", "USD"})
        self.assertIsNone(noah["input_tokens_known"])
        self.assertEqual(noah["incomplete"], 1)
        filtered = daily_report(self.root, agent="mary")
        self.assertEqual(filtered["rows"], [mary])
        stream = io.StringIO()
        write_csv(filtered, stream)
        row, = csv.DictReader(io.StringIO(stream.getvalue()))
        self.assertEqual(json.loads(row["cost_by_currency"]), mary["cost_by_currency"])
        self.assertNotIn("private", stream.getvalue())
        with self.assertRaises(ValueError):
            daily_report(self.root, agent="*")

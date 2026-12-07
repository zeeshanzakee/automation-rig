# Implementation status
Working bootstrap: structured project creation, independent Git init, manifest and backlog schemas, project discovery, requirements scaffolding, SQLite event persistence, basic read-only dashboards with live SSE snapshots and scope-filtered events. Tests cover these basics.

Partial: Chroma adapter (dependency unavailable in build environment), monitor invalid-edit handling (in-memory last valid), event persistence (SQLite only; JSONL outbox not yet implemented), scoped dashboards (shared backend), port assignment (not concurrency-safe), atomic writes (no optimistic locking), minimal schemas (not full lifecycle contracts).

Planned: all 62 skill execution bindings, full registry validation and tool contracts, workflow orchestration, provider adapters and token ledger, full dashboards/KPIs, durable replay/outbox, watcher, independent projections, weekly scheduler and KM, isolated worktree promotion, permission enforcement, security hardening. Backlog is authoritative. Do not treat preliminary code as production security isolation. Local trusted use only. Dependency ranges need pinning after local compatibility tests.

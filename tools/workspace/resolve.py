"""Resolve a stable workspace reference from a validated discovery result."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def _result(status: str, *, workspace: Mapping[str, str] | None = None, code: str | None = None, path: str = "target_id") -> dict[str, Any]:
    return {
        "status": status,
        "workspace": dict(workspace) if workspace is not None else None,
        "issues": [] if code is None else [{"code": code, "path": path}],
        "error": None if code is None else {"code": code},
    }


def run(payload: object, context: object) -> dict[str, Any]:
    """Resolve exact ID first, then exact display name; never resolve paths."""
    del context
    if not isinstance(payload, Mapping) or set(payload) != {"target_id", "workspace_records"}:
        return _result("rejected", code="invalid_input", path="$")
    target = payload["target_id"]
    records = payload["workspace_records"]
    if not isinstance(target, str) or not target.strip() or "/" in target or "\\" in target or target in {".", ".."}:
        return _result("denied", code="invalid_target_path")
    if not isinstance(records, list):
        return _result("rejected", code="invalid_workspace_discovery", path="workspace_records")

    normalized: list[Mapping[str, str]] = []
    seen_ids: set[str] = set()
    for index, record in enumerate(records):
        if (
            not isinstance(record, Mapping)
            or set(record) != {"id", "name", "type"}
            or any(not isinstance(record.get(key), str) or not record[key].strip() for key in ("id", "name", "type"))
        ):
            return _result("rejected", code="invalid_workspace_discovery", path=f"workspace_records.{index}")
        if record["id"] in seen_ids:
            return _result("rejected", code="duplicate_workspace_id", path=f"workspace_records.{index}.id")
        seen_ids.add(record["id"])
        normalized.append(record)

    exact = [record for record in normalized if record["id"] == target]
    matches = exact or [record for record in normalized if record["name"] == target]
    if len(matches) > 1:
        return _result("ambiguous", code="ambiguous_workspace")
    if not matches:
        return _result("not_found", code="workspace_not_found")
    record = matches[0]
    return _result("resolved", workspace={"id": record["id"], "name": record["name"], "type": record["type"]})

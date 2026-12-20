"""Registered-schema lookup and exact structured reference validation."""
from tools.schema.validate import _contract_catalogue
from tools.core.common import resolve_references


def load(payload, context):
    try:
        catalogue, _ = _contract_catalogue()
        schema = catalogue.get(payload["schema_id"])
    except ValueError:
        return {"status": "rejected", "reason": "schema_catalogue_invalid"}
    if schema is None:
        return {"status": "rejected", "reason": "unknown_schema"}
    return {"status": "ok", "schema_id": payload["schema_id"], "schema": schema}


def validate_references(payload, context):
    result = resolve_references(payload, context)
    return {**result, "valid": result["status"] == "ok"}

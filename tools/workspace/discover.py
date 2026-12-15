"""Discover the statically authorised Rig Build workspace, read only."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from engine.foundation import ROOT as FOUNDATION_ROOT, check, discover as foundation_discover, read


_AUTHORISED_WORKSPACE_IDS = frozenset({"rig-build"})


def run(payload: object, context: object) -> dict[str, Any]:
    """Use the trusted root and return only IDs covered by the static permission scope."""
    del context
    if not isinstance(payload, Mapping) or set(payload) != {"workspace_root_id"} or payload.get("workspace_root_id") not in _AUTHORISED_WORKSPACE_IDS:
        return {
            "status": "rejected", "workspaces": [], "warnings": [],
            "error": {"code": "unauthorised_workspace_root"},
        }

    discovered = foundation_discover(FOUNDATION_ROOT)
    authorised = [
        {"id": manifest["id"], "name": manifest["name"], "type": manifest["type"]}
        for _path, manifest in discovered
        if manifest.get("id") in _AUTHORISED_WORKSPACE_IDS
    ]
    warnings: list[dict[str, str]] = []
    if not authorised:
        manifest_path = FOUNDATION_ROOT / "rig-build" / "project.json"
        try:
            if manifest_path.is_symlink() or manifest_path.parent.is_symlink():
                raise ValueError("symlinked manifest")
            manifest_path.resolve(strict=True).relative_to(FOUNDATION_ROOT.resolve(strict=True))
            check("project", read(manifest_path))
        except Exception:
            warnings.append({"code": "invalid_manifest", "path": "rig-build/project.json"})
    return {"status": "discovered", "workspaces": authorised, "warnings": warnings, "error": None}

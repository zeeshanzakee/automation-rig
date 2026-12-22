"""Discover exactly one authorized stable workspace, never scan other projects."""
from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path
from collections.abc import Mapping

from jsonschema.exceptions import ValidationError
from engine.foundation import ROOT as FOUNDATION_ROOT, check, read
from engine.permissions import PermissionDecision
from engine.platform_support import portable_component, is_link_or_reparse, native_effects_supported

def valid_workspace_id(value):
    return isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,62}", value) is not None and portable_component(value)

def permission_scopes(payload, root, *, resolve=False):
    try:
        target = payload["target_id" if resolve else "workspace_root_id"]
        if not valid_workspace_id(target):
            return None
        scope = {"workspace.read": {"resource": "workspace", "workspace_id": target}}
        if not resolve:
            root=Path(root).resolve(strict=True)
            path = root if target == "rig-build" else root / "projects" / target / "project.json"
            scope["filesystem.discover"] = {"resource": "filesystem", "path": str(path)}
        return scope
    except (KeyError, TypeError, OSError, ValueError):
        return None

def _read_project_manifest(root, target):
    """POSIX descriptor-relative read. No unverified Windows native traversal."""
    if not native_effects_supported():
        raise ValueError("platform_native_effects_unavailable")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptors = []
    try:
        fd = os.open(root, flags);descriptors.append(fd)
        for part in ("projects", target):
            fd = os.open(part, flags, dir_fd=fd);descriptors.append(fd)
        fd = os.open("project.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        descriptors.append(fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 65536:
            raise ValueError("invalid_manifest")
        with os.fdopen(os.dup(fd), "rb") as stream:
            data = stream.read(65537)
        if len(data)>65536: raise ValueError("invalid_manifest")
        return json.loads(data.decode("utf-8"))
    finally:
        for fd in reversed(descriptors):
            os.close(fd)

def _result(status, records=(), warning=None):
    return {"status":status,"workspaces":list(records),"warnings":[] if warning is None else [warning],"error":None}

def run(payload, context):
    if not isinstance(payload, Mapping) or set(payload)!={"workspace_root_id"} or not valid_workspace_id(payload["workspace_root_id"]):
        return {"status":"rejected","workspaces":[],"warnings":[],"error":{"code":"unauthorised_workspace_root"}}
    target=payload["workspace_root_id"]
    try:
        if target=="rig-build":
            # Preserve historical Rig Build grant, but stop scanning other project records.
            manifest_path=FOUNDATION_ROOT/"rig-build"/"project.json"
            if is_link_or_reparse(manifest_path) or is_link_or_reparse(manifest_path.parent):
                raise ValueError("invalid_manifest")
            manifest=check("project",read(manifest_path))
            expected_type="rig_development"
        else:
            scopes=context.get("_trusted_permission_scopes",{}) if isinstance(context,Mapping) else {}
            checker=context.get("_trusted_permission_check") if isinstance(context,Mapping) else None
            path=Path(scopes["filesystem.discover"]["path"])
            root=path.parents[2]
            if scopes!=permission_scopes(payload,root) or not callable(checker):
                raise ValueError("trusted_scope_required")
            for permission,scope in scopes.items():
                decision=checker(permission,scope)
                if not isinstance(decision,PermissionDecision) or not decision.allowed or decision.reason_code!="allowed":
                    raise ValueError("permission_denied")
            manifest=check("project",_read_project_manifest(root,target))
            for permission,scope in scopes.items():
                decision=checker(permission,scope)
                if not isinstance(decision,PermissionDecision) or not decision.allowed or decision.reason_code!="allowed":
                    raise ValueError("permission_denied")
            expected_type="project"
        if manifest["id"]!=target or manifest["type"]!=expected_type:
            raise ValueError("manifest_identity_mismatch")
        return _result("discovered", [{k:manifest[k] for k in ("id","name","type")}])
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, ValidationError):
        return _result("discovered",warning={"code":"invalid_manifest","path":"rig-build/project.json" if target=="rig-build" else "project.json"})

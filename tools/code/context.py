"""Read-only AST projection of one explicitly authorised committed Python blob."""
import hashlib
import re
import subprocess

from engine.coding_context import project_python
from engine.context_discovery import _entry, _git_bytes, _safe_path, _SECRET
from engine.publish_preflight import SECRET
from engine.permissions import PermissionDecision
from tools.filesystem import common as fs


def permission_scopes(payload, permissions):
    try:
        root, target = fs.safe_target(payload)
        if not _safe_path(payload["path"]) or target.suffix != ".py":
            return None
        if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", payload["commit"]):
            return None
        return {"filesystem.read": {"resource": "filesystem", "path": str(target)},
                "git.read": {"resource": "git_repository", "path": str(root),
                             "commit": payload["commit"]}}
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return None


def analyse_ast(payload, context):
    try:
        scopes = permission_scopes(payload, None)
        if scopes is None or context.get("_trusted_permission_scopes") != scopes:
            raise ValueError("scope")
        check = context.get("_trusted_permission_check")
        decision = check("git.read", scopes["git.read"])
        if not isinstance(decision, PermissionDecision) or not decision.allowed or decision.reason_code != "allowed":
            raise ValueError("denied")
        root, _ = fs._authorize(payload, context, ["filesystem.read"])
        commit = payload["commit"]
        if (_git_bytes(root, "rev-parse", "--show-toplevel").decode().strip() != str(root)
                or _git_bytes(root, "cat-file", "-t", commit).strip() != b"commit"):
            raise ValueError("repository")
        oid, size = _entry(root, commit, payload["path"])
        if size > 262144:
            raise ValueError("oversize")
        raw = _git_bytes(root, "cat-file", "blob", oid)
        text = raw.decode("utf-8")
        if len(raw) != size or b"\0" in raw or SECRET.search(raw) or _SECRET.search(text):
            raise ValueError("sensitive")
        projection = project_python(text, payload["selection"])
        return {"status": "ok", "commit": commit, "path": payload["path"],
                "sha256": hashlib.sha256(raw).hexdigest(), "projection": projection}
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, SyntaxError, subprocess.SubprocessError):
        return {"status": "rejected", "reason": "context_policy_or_projection_failed"}

"""Local staged-source preflight, advisory syntax review and component inventory.

Does not sign, activate, change gates or certify a release. Uses Git's staged
blobs and ignores untracked content. Never returns snippets or credential values.
"""
from __future__ import annotations

import ast
from hashlib import sha256
from importlib import metadata
import json
from pathlib import Path
import platform
import subprocess

from engine.publish_preflight import SECRET, git, suspicious_path


def inventory():
    packages = set()
    for dist in metadata.distributions():
        name = dist.metadata.get("Name")
        if name and dist.version:
            packages.add((name, dist.version))
    return [dict(name=name, version=version, ecosystem="python") for name, version in sorted(packages)]


def review(root, *, scanner=SECRET, advisory=True):
    """Return blocked for incomplete inputs, failed for a finding. Never infer release readiness."""
    failures, warnings = [], []
    manifest = []
    result = dict(status="blocked", issues=failures, advisory=warnings,
                  release_authority=False, schema_version=1)
    if not callable(getattr(scanner, "search", None)):
        return dict(result, reason="scanner_unavailable")
    try:
        before = git(root, "ls-files", "--stage", "-z")
        if not before:
            return dict(result, reason="empty_index")
        blobs = {}
        for line in before.rstrip(b"\0").split(b"\0"):
            header, file = line.split(b"\t", 1)
            mode, oid, stage = header.decode().split()
            if stage != "0" or mode not in {"100644", "100755"}:
                return dict(result, reason="unsafe_or_unmerged_index")
            blobs.setdefault(oid, []).append((file.decode(), mode))
        # One bounded process, no external filters and no checkout of submitted content.
        request = "".join(k + "\n" for k in blobs).encode()
        sizes = subprocess.run(["git","-C",str(root),"cat-file","--batch-check"],
                               input=request, capture_output=True, check=True).stdout.splitlines()
        if any(len(row.split()) != 3 or row.split()[1] != b"blob" for row in sizes):
            return dict(result, reason="blob_unavailable")
        if sum(int(row.split()[2]) for row in sizes) > 128 * 1024 * 1024:
            return dict(result, reason="oversize_index")
        data = subprocess.run(["git","-C",str(root),"cat-file","--batch"],input=request,
                              capture_output=True, check=True).stdout
        pos = 0
        for oid, files in blobs.items():
            end = data.index(b"\n", pos)
            key, kind, size = data[pos:end].decode().split()
            pos = end + int(size) + 2
            body = data[end+1:pos-1]
            if key != oid or kind != "blob" or len(body) != int(size) or data[pos-1:pos] != b"\n":
                return dict(result, reason="blob_read_failed")
            hit = scanner.search(body)
            for path, mode in files:
                if hit or suspicious_path(path):
                    failures.append(dict(kind="sensitive_content_or_path", blob=oid))
                    continue
                manifest.append(dict(file=path, mode=mode, blob=oid, sha256=sha256(body).hexdigest()))
                if advisory and path.endswith(".py"):
                    try:
                        ast.parse(body)
                    except (SyntaxError, ValueError, UnicodeError, RecursionError):
                        warnings.append(dict(kind="python_syntax", blob=oid))
        if failures:
            return dict(result, status="failed", reason="potential_secret")
        components = inventory()
        if not components or before != git(root, "ls-files", "--stage", "-z"):
            return dict(result, reason="incomplete_inventory_or_index_changed")
        return dict(result, status="checked", index_sha256=sha256(before).hexdigest(), source=manifest,
                    python=platform.python_version(), installed_python_components=components,
                    scope="Staged Git files and installed Python distributions. Independent release checks remain required.")
    except (OSError, ValueError, subprocess.CalledProcessError, RuntimeError):
        return dict(result, reason="review_incomplete")


if __name__ == "__main__":
    check = review(Path.cwd())
    print(json.dumps(check, indent=2))
    raise SystemExit(0 if check["status"] == "checked" else 1)

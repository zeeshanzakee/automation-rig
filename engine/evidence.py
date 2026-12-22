"""Deterministic fingerprints for repository source inputs.

The manifest includes tracked files, non-ignored untracked files, deleted
tracked paths, and symlink target identities. Evidence/runtime/secret outputs
are excluded so recording a result cannot invalidate the source it describes.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
from pathlib import Path, PurePosixPath
import stat
import subprocess
import sys
from datetime import datetime, timezone
import xml.etree.ElementTree as ET
from typing import Callable, Iterable

from jsonschema import Draft202012Validator

from engine.permissions import PermissionDecision
from engine.process import ProcessPolicy, run_process


class FingerprintError(RuntimeError):
    """A stable source manifest could not be produced."""

    def __init__(self, code: str, path: str | None = None) -> None:
        self.code = code
        self.path = path
        super().__init__(code if path is None else f"{code}:{path}")


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _safe_repo_file(root: Path, relative: str, *, kind: str) -> Path | None:
    """Resolve a repository-relative file while rejecting traversal and escapes."""
    if not isinstance(relative, str) or not relative or "\x00" in relative:
        return None
    candidate = PurePosixPath(relative)
    if candidate.is_absolute() or any(part in {"", ".", ".."} for part in candidate.parts):
        return None
    if kind == "output" and (len(candidate.parts) < 5 or candidate.suffix.lower() != ".xml"):
        return None
    try:
        current = root
        for part in candidate.parts:
            current = current / part
            try:
                if stat.S_ISLNK(current.lstat().st_mode):
                    return None
            except FileNotFoundError:
                if kind == "test":
                    return None
        path = root.joinpath(*candidate.parts).resolve(strict=(kind == "test"))
        path.relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return None
    if kind == "test":
        if not candidate.parts or candidate.parts[0] != "tests" or not path.is_file():
            return None
    elif (
        len(candidate.parts) < 4
        or candidate.parts[:3] != ("rig-build", "builds", candidate.parts[2])
        or candidate.parts[3] != "evidence"
    ):
        return None
    return path


def _junit_counts(xml_path: Path) -> dict[str, int] | None:
    try:
        root = ET.parse(xml_path).getroot()
    except (OSError, ET.ParseError):
        return None
    suites = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))
    if not suites or root.tag not in {"testsuite", "testsuites"}:
        return None
    cases = []
    try:
        total = sum(int(suite.attrib.get("tests", "0")) for suite in suites)
        failures = sum(int(suite.attrib.get("failures", "0")) for suite in suites)
        errors = sum(int(suite.attrib.get("errors", "0")) for suite in suites)
        skipped = sum(int(suite.attrib.get("skipped", "0")) for suite in suites)
        for suite in suites:
            suite_cases = suite.findall("testcase")
            if int(suite.attrib.get("tests", "0")) != len(suite_cases):
                return None
            cases.extend(suite_cases)
    except ValueError:
        return None
    failed = failures + errors
    actual_failures = sum(case.find("failure") is not None for case in cases)
    actual_errors = sum(case.find("error") is not None for case in cases)
    actual_skipped = sum(case.find("skipped") is not None for case in cases)
    if (total <= 0 or min(total, failed, skipped) < 0 or failed + skipped > total
            or failures != actual_failures or errors != actual_errors or skipped != actual_skipped):
        return None
    if failed == 0 and skipped == 0:
        # Share the strict passing-report validation used by regression acceptance:
        # every declared case must exist, be uniquely identified, and contain no
        # failure, error or skip element.
        try:
            from engine.regression import _passing_nodes

            if len(_passing_nodes(xml_path.read_bytes())) != total:
                return None
        except (OSError, KeyError, ValueError, ET.ParseError):
            return None
    return {"total_count": total, "passed_count": total - failed - skipped,
            "failed_count": failed, "blocked_count": 0, "skipped_count": skipped}


def capture_pytest_evidence(
    repo_root: str | os.PathLike[str],
    *,
    task_id: str,
    test_paths: Iterable[str],
    interpreter: str | os.PathLike[str],
    process_policy: ProcessPolicy,
    junit_xml_path: str,
    dependency_config_fingerprint: str,
    actor: str = "Codex agent",
    timeout_seconds: float = 900,
    source_paths_provider: Callable[[], Iterable[str | bytes]] | None = None,
    evidence_write_check: Callable[[Path], PermissionDecision] | None = None,
) -> dict[str, object]:
    """Run only fixed pytest argv through the trusted process runner and capture evidence."""
    try:
        root = Path(repo_root).resolve(strict=True)
        executable = Path(interpreter).resolve(strict=True)
    except (OSError, RuntimeError, TypeError, ValueError):
        return {"status": "failed", "reason_code": "runner_input_invalid", "exit_code": None}
    tests = list(test_paths)
    if (not tests or any(_safe_repo_file(root, item, kind="test") is None for item in tests)
            or len(set(tests)) != len(tests)
            or not isinstance(task_id, str) or not task_id
            or not isinstance(actor, str) or not actor
            or not isinstance(dependency_config_fingerprint, str)
            or len(dependency_config_fingerprint) != 64
            or any(char not in "0123456789abcdef" for char in dependency_config_fingerprint)
            or not isinstance(timeout_seconds, (int, float)) or timeout_seconds <= 0 or timeout_seconds > 3600):
        return {"status": "failed", "reason_code": "runner_input_invalid", "exit_code": None}
    output_path = _safe_repo_file(root, junit_xml_path, kind="output")
    if output_path is None:
        return {"status": "failed", "reason_code": "junit_path_invalid", "exit_code": None}
    if evidence_write_check is not None:
        try:
            decision = evidence_write_check(output_path)
        except Exception:
            decision = None
        if not isinstance(decision, PermissionDecision) or not decision.allowed or decision.reason_code != "allowed":
            return {"status": "blocked", "reason_code": "evidence_write_denied", "exit_code": None}
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if output_path.exists():
            if process_policy.candidate_isolation is not None:
                return {"status": "blocked", "reason_code": "candidate_junit_already_exists", "exit_code": None}
            output_path.unlink()
        before_paths = source_paths_provider() if source_paths_provider is not None else None
        before_manifest = source_fingerprint(root, paths=before_paths, semantic_backlog=True)
    except (OSError, FingerprintError):
        return {"status": "failed", "reason_code": "source_fingerprint_failed", "exit_code": None}

    argv = [str(interpreter), "-m", "pytest", "-q", *tests, f"--junitxml={junit_xml_path}"]
    request = {"argv": argv, "cwd": str(root), "env": {},
               "timeout_seconds": float(timeout_seconds), "max_output_bytes": 1048576}
    started = _utc_timestamp()
    process_result = run_process(request, policy=process_policy)
    finished = _utc_timestamp()
    try:
        after_paths = source_paths_provider() if source_paths_provider is not None else None
        after_manifest = source_fingerprint(root, paths=after_paths, semantic_backlog=True)
    except FingerprintError:
        return {"status": "stale", "reason_code": "source_fingerprint_failed_after_run",
                "exit_code": process_result.exit_code, "command": argv, "output": process_result.output}
    common = {"exit_code": process_result.exit_code, "command": argv,
              "output": process_result.output, "started_at": started, "finished_at": finished,
              "source_fingerprint": {"before": {"digest": before_manifest["digest"], "files": before_manifest["files"]},
                                     "after": {"digest": after_manifest["digest"], "files": after_manifest["files"]}}}
    if before_manifest["digest"] != after_manifest["digest"]:
        return {"status": "stale", "reason_code": "source_changed_during_run", **common}
    if process_result.status == "blocked_environment":
        return {"status": "blocked", "reason_code": process_result.reason_code, **common}
    if not output_path.is_file():
        return {"status": "incomplete", "reason_code": "junit_xml_missing", **common}
    counts = _junit_counts(output_path)
    if counts is None:
        return {"status": "incomplete", "reason_code": "junit_xml_invalid", **common}
    if process_result.exit_code is None:
        outcome = "blocked"
    elif process_result.exit_code == 0:
        outcome = "passed"
    elif counts["failed_count"] > 0:
        outcome = "failed"
    else:
        return {"status": "failed", "reason_code": "pytest_exit_nonzero",
                "junit_xml": {"path": junit_xml_path, "sha256": hashlib.sha256(output_path.read_bytes()).hexdigest()},
                "result_counts": counts, **common}
    evidence = {
        "schema_version": "1.0.0", "verification_status": "captured", "task_id": task_id,
        "actor": actor, "command": argv,
        "interpreter": f"{interpreter} ({sys.version.split()[0]})",
        "dependency_config_fingerprint": dependency_config_fingerprint,
        "source_fingerprint": {"digest": before_manifest["digest"], "files": before_manifest["files"],
                               "before": common["source_fingerprint"]["before"],
                               "after": common["source_fingerprint"]["after"],
                               "tested": {"digest": before_manifest["digest"], "files": before_manifest["files"]}},
        "started_at": started, "finished_at": finished,
        "result": {"exit_code": process_result.exit_code if process_result.exit_code is not None else 1,
                   **counts, "outcome": outcome},
        "junit_xml": {"path": junit_xml_path, "sha256": hashlib.sha256(output_path.read_bytes()).hexdigest()},
        "environment": {"python": sys.version.split()[0], "platform": platform.platform(),
                        "working_directory": str(root)},
    }
    current = {"digest": after_manifest["digest"], "files": after_manifest["files"]}
    validation = validate_test_evidence(evidence, current)
    status = validation["status"]
    if outcome == "failed" and status == "failed":
        status = "failed"
    elif outcome == "blocked" and status == "blocked":
        status = "blocked"
    elif outcome == "passed" and status == "eligible":
        status = "passed"
    return {"status": status, "reason_code": validation["reason_code"],
            "evidence": evidence, **common}


def reconcile_human_test_evidence(
    evidence: object, *, repo_root: str | os.PathLike[str], current_source_fingerprint: object
) -> dict[str, object]:
    """Accept human-attributed evidence only after source, JUnit and counts reconcile."""
    if not isinstance(evidence, dict) or evidence.get("actor") != "human":
        return {"status": "invalid", "reason_code": "human_actor_required"}
    return validate_recorded_test_run(
        evidence, repo_root=repo_root, current_source_fingerprint=current_source_fingerprint,
    )


def validate_recorded_test_run(
    evidence: object, *, repo_root: str | os.PathLike[str], current_source_fingerprint: object,
) -> dict[str, object]:
    """Check the recorded source, outcomes, and on-disk JUnit artifact together."""
    validation = validate_test_evidence(evidence, current_source_fingerprint)
    if validation["status"] not in {"eligible", "failed", "blocked"}:
        return validation
    try:
        root = Path(repo_root).resolve(strict=True)
        relative = evidence["junit_xml"]["path"]
        xml_path = _safe_repo_file(root, relative, kind="output")
        if xml_path is None or not xml_path.is_file():
            return {"status": "incomplete", "reason_code": "junit_xml_missing"}
        digest = hashlib.sha256(xml_path.read_bytes()).hexdigest()
        if digest != evidence["junit_xml"].get("sha256"):
            return {"status": "invalid", "reason_code": "junit_xml_hash_mismatch"}
        counts = _junit_counts(xml_path)
        if counts is None or any(evidence["result"].get(key) != value for key, value in counts.items()):
            return {"status": "invalid", "reason_code": "junit_xml_counts_mismatch"}
    except (OSError, KeyError, TypeError, ValueError):
        return {"status": "invalid", "reason_code": "test_evidence_invalid"}
    return validation


def validate_test_evidence(
    evidence: object,
    current_source_fingerprint: object,
    *,
    schema_path: str | os.PathLike[str] | None = None,
) -> dict[str, object]:
    """Validate a recorded test run and determine whether it is reusable.

    A passing record is eligible only when its source stayed unchanged during
    execution and the tested fingerprint still matches the current source.
    Failed and blocked outcomes remain explicit and are never converted to a
    pass. The caller owns persistence and test-runner output capture.
    """
    contract = Path(schema_path) if schema_path is not None else Path(__file__).resolve().parents[1] / "contracts/test-evidence.v1.schema.json"
    try:
        schema = json.loads(contract.read_text())
        errors = list(Draft202012Validator(schema).iter_errors(evidence))
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return {"status": "invalid", "reason_code": "evidence_schema_unavailable"}
    if errors:
        error = min(errors, key=lambda entry: (list(map(str, entry.absolute_path)), entry.validator or ""))
        return {
            "status": "invalid",
            "reason_code": "evidence_schema_invalid",
            "path": "/" + "/".join(str(part) for part in error.absolute_path),
        }

    assert isinstance(evidence, dict)
    fingerprints = evidence["source_fingerprint"]
    before = fingerprints["before"]
    after = fingerprints["after"]
    tested = fingerprints["tested"]
    if before != after:
        return {"status": "invalid", "reason_code": "source_changed_during_run"}
    if fingerprints["digest"] != tested["digest"] or fingerprints["files"] != tested["files"]:
        return {"status": "invalid", "reason_code": "source_fingerprint_inconsistent"}
    if not isinstance(current_source_fingerprint, dict):
        return {"status": "invalid", "reason_code": "current_fingerprint_invalid"}
    current = {
        "digest": current_source_fingerprint.get("digest"),
        "files": current_source_fingerprint.get("files"),
    }
    if tested != current:
        return {"status": "stale", "reason_code": "source_fingerprint_changed"}

    result = evidence["result"]
    exit_code = result["exit_code"]
    failed = result["failed_count"]
    blocked = result["blocked_count"]
    outcome = result["outcome"]
    accounted = (
        result["passed_count"] + failed + blocked + result["skipped_count"]
    )
    if accounted != result["total_count"]:
        return {"status": "invalid", "reason_code": "test_result_counts_inconsistent"}
    consistent = (
        (outcome == "passed" and exit_code == 0 and failed == 0 and blocked == 0)
        or (outcome == "failed" and exit_code != 0 and failed > 0)
        or (outcome == "blocked" and exit_code != 0 and blocked > 0 and failed == 0)
    )
    if not consistent:
        return {"status": "invalid", "reason_code": "test_result_counts_inconsistent"}
    if blocked:
        return {"status": "blocked", "reason_code": "test_run_blocked"}
    if failed:
        return {"status": "failed", "reason_code": "test_run_failed"}
    if result["passed_count"] == 0:
        return {"status": "blocked", "reason_code": "no_passing_tests"}
    return {"status": "eligible", "reason_code": "current_passing_evidence"}


_EXCLUDED_PARTS = frozenset({
    ".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".rig",
    "runtime", "secrets", ".secrets",
})
_SECRET_SUFFIXES = frozenset({".pem", ".p12", ".pfx", ".key"})
_SECRET_NAMES = frozenset({".netrc", "credentials", "credentials.json", "id_rsa", "id_ed25519"})
_BACKLOG_LIFECYCLE_FIELDS = frozenset({
    "status", "evidence_status", "evidence_ref", "implementation_evidence_ref",
})


def _backlog_semantic_digest(path: Path) -> str:
    """Hash backlog meaning while ignoring only mutable lifecycle evidence fields."""
    document = json.loads(path.read_text())

    def normalize_item(item: object) -> object:
        if not isinstance(item, dict):
            return item
        result = {key: value for key, value in item.items() if key not in _BACKLOG_LIFECYCLE_FIELDS}
        if isinstance(item.get("subtasks"), list):
            result["subtasks"] = [normalize_item(child) for child in item["subtasks"]]
        return result

    if not isinstance(document, dict):
        raise FingerprintError("backlog_semantic_document_invalid")
    semantic = dict(document)
    if isinstance(document.get("items"), list):
        semantic["items"] = [normalize_item(item) for item in document["items"]]
    if isinstance(document.get("restoration_records"), list):
        semantic["restoration_records"] = [normalize_item(item) for item in document["restoration_records"]]
    canonical = json.dumps(semantic, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _excluded(path: PurePosixPath) -> bool:
    parts = path.parts
    if any(part in _EXCLUDED_PARTS for part in parts):
        return True
    # The registered evidence tool namespace is executable source, not a
    # generated evidence directory. Continue excluding evidence outputs in
    # all other locations (including nested evidence outputs in this namespace).
    if "evidence" in parts and not (parts[:2] == ("tools", "evidence") and "evidence" not in parts[2:]):
        return True
    name = parts[-1] if parts else ""
    if name in {".DS_Store", ".rig-worktree.lock"}:
        return True
    if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
        return True
    if name.lower() in _SECRET_NAMES or name.lower().endswith((".secret", ".token")):
        return True
    if Path(name).suffix.lower() in _SECRET_SUFFIXES:
        return True
    return False


def _git_paths(root: Path) -> list[str]:
    """Read the repository's tracked and non-ignored untracked path names."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update({
        "GIT_OPTIONAL_LOCKS": "0",
    })
    try:
        result = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            cwd=root,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise FingerprintError("git_path_enumeration_failed") from exc
    if result.returncode != 0:
        raise FingerprintError("git_path_enumeration_failed")
    return [os.fsdecode(value) for value in result.stdout.split(b"\0") if value]


def _canonical_relative_path(raw: str | bytes) -> PurePosixPath:
    value = os.fsdecode(raw) if isinstance(raw, bytes) else raw
    if not isinstance(value, str) or not value or "\0" in value:
        raise FingerprintError("invalid_source_path")
    # Git reports slash-separated repository-relative names. Reject absolute
    # and traversal paths rather than normalising them into the repository.
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise FingerprintError("unsafe_source_path", value)
    return path


def _hash_link_target(target: str) -> str:
    return hashlib.sha256(os.fsencode(target)).hexdigest()


def _read_entry(root: Path, path: PurePosixPath) -> dict[str, object]:
    relative = path.as_posix()
    parts = path.parts
    directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        current_fd = os.open(root, directory_flags)
    except OSError as exc:
        raise FingerprintError("source_root_unavailable") from exc

    opened_dirs: list[int] = [current_fd]
    try:
        for parent_index, parent in enumerate(parts[:-1]):
            try:
                next_fd = os.open(parent, directory_flags, dir_fd=current_fd)
            except FileNotFoundError:
                return {"path": relative, "kind": "deleted"}
            except OSError as exc:
                try:
                    parent_stat = os.stat(parent, dir_fd=current_fd, follow_symlinks=False)
                except OSError:
                    if isinstance(exc, NotADirectoryError):
                        return {"path": relative, "kind": "blocked_by_non_directory"}
                    raise FingerprintError("source_path_unreadable", relative) from exc
                if stat.S_ISLNK(parent_stat.st_mode):
                    target = os.readlink(parent, dir_fd=current_fd)
                    return {
                        "path": relative,
                        "kind": "symlink_parent",
                        "link_path": "/".join(parts[:parent_index + 1]),
                        "target_sha256": _hash_link_target(target),
                    }
                if isinstance(exc, NotADirectoryError):
                    return {"path": relative, "kind": "blocked_by_non_directory"}
                raise FingerprintError("source_path_unreadable", relative) from exc
            opened_dirs.append(next_fd)
            current_fd = next_fd

        name = parts[-1]
        try:
            entry_stat = os.stat(name, dir_fd=current_fd, follow_symlinks=False)
        except FileNotFoundError:
            return {"path": relative, "kind": "deleted"}
        if stat.S_ISLNK(entry_stat.st_mode):
            target = os.readlink(name, dir_fd=current_fd)
            return {
                "path": relative,
                "kind": "symlink",
                "target_sha256": _hash_link_target(target),
            }
        if not stat.S_ISREG(entry_stat.st_mode):
            return {
                "path": relative,
                "kind": "non_regular",
                "mode": stat.S_IFMT(entry_stat.st_mode),
            }

        try:
            file_fd = os.open(name, os.O_RDONLY | nofollow, dir_fd=current_fd)
        except OSError as exc:
            raise FingerprintError("source_file_unreadable", relative) from exc
        try:
            before = os.fstat(file_fd)
            if not stat.S_ISREG(before.st_mode):
                raise FingerprintError("source_file_changed_type", relative)
            digest = hashlib.sha256()
            while True:
                chunk = os.read(file_fd, 1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
            after = os.fstat(file_fd)
            stable_fields = (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
            final_fields = (after.st_size, after.st_mtime_ns, after.st_ctime_ns)
            if stable_fields != final_fields:
                raise FingerprintError("source_changed_during_read", relative)
        finally:
            os.close(file_fd)
        return {
            "path": relative,
            "kind": "file",
            "sha256": digest.hexdigest(),
            "executable": bool(entry_stat.st_mode & 0o111),
        }
    except FingerprintError:
        raise
    except OSError as exc:
        raise FingerprintError("source_path_unreadable", relative) from exc
    finally:
        for descriptor in reversed(opened_dirs):
            os.close(descriptor)


def source_fingerprint(
    repo_root: str | os.PathLike[str],
    *,
    paths: Iterable[str | bytes] | None = None,
    semantic_backlog: bool | None = None,
) -> dict[str, object]:
    """Return a stable SHA-256 manifest for source paths under ``repo_root``.

    ``paths`` is available for deterministic callers and tests; production
    callers should omit it to use Git's tracked and non-ignored untracked set.
    The manifest's ``files`` map is suitable for existing evidence freshness
    checks, while ``entries`` also records deletions and symlink identities.
    Trusted permission-scoped enumeration uses ``semantic_backlog=True`` to
    match canonical Git enumeration. Explicit legacy subsets retain raw hashes
    unless that mode is requested; historical evidence is not rewritten.
    """
    from engine.platform_support import native_effects_supported
    if not native_effects_supported():
        raise FingerprintError("platform_native_effects_unavailable")
    supplied_root = Path(repo_root)
    try:
        root = supplied_root.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise FingerprintError("source_root_unavailable") from exc
    if not root.is_dir():
        raise FingerprintError("source_root_unavailable")

    normalize_backlog = paths is None if semantic_backlog is None else semantic_backlog
    raw_paths = _git_paths(root) if paths is None else list(paths)
    canonical: dict[str, PurePosixPath] = {}
    for raw in raw_paths:
        relative = _canonical_relative_path(raw)
        if not _excluded(relative):
            canonical[relative.as_posix()] = relative
    ordered = sorted(canonical, key=os.fsencode)
    entries = [_read_entry(root, canonical[name]) for name in ordered]
    files: dict[str, str] = {}
    fingerprint_entries: list[dict[str, object]] = []
    for entry in entries:
        normalized = dict(entry)
        if entry.get("kind") == "file":
            relative = str(entry["path"])
            digest = entry["sha256"]
            if relative == "rig-build/backlog.json" and normalize_backlog:
                try:
                    digest = _backlog_semantic_digest(root / relative)
                except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
                    raise FingerprintError("backlog_semantic_fingerprint_failed", relative) from exc
                normalized["sha256"] = digest
            files[relative] = str(digest)
        fingerprint_entries.append(normalized)
    manifest = {"version": 1, "entries": fingerprint_entries}
    canonical_json = json.dumps(
        manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    return {
        "algorithm": "sha256",
        "digest": hashlib.sha256(canonical_json).hexdigest(),
        "files": files,
        "entries": fingerprint_entries,
    }

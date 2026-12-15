import json
import hashlib
import os
import subprocess
import sys
import venv
from pathlib import Path

import pytest

from engine.permissions import PermissionDecision
from engine.process import ProcessPolicy, ProcessResult
from engine.preflight import _METADATA_PROBE, check_dependency, resolve_interpreter, select_development_environment


@pytest.mark.unit
def test_explicit_absolute_interpreter_is_selected_without_execution(tmp_path):
    result = resolve_interpreter(tmp_path, Path(sys.executable))

    assert result.path == Path(os.path.abspath(sys.executable))
    assert result.canonical_path == Path(sys.executable).resolve()
    assert result.source == "explicit"


@pytest.mark.unit
def test_explicit_relative_interpreter_resolves_from_workspace(tmp_path):
    candidate = tmp_path / "bin" / "python"
    candidate.parent.mkdir()
    candidate.symlink_to(Path(sys.executable))

    result = resolve_interpreter(tmp_path, "bin/python")

    assert result.path == tmp_path / "bin" / "python"
    assert result.canonical_path == Path(sys.executable).resolve()
    assert result.source == "explicit"


@pytest.mark.integration
def test_workspace_virtualenv_is_preferred_to_current_interpreter(tmp_path):
    environment = tmp_path / ".venv"
    venv.EnvBuilder(with_pip=False, symlinks=(os.name != "nt")).create(environment)
    candidate = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")

    result = resolve_interpreter(tmp_path)

    assert result.path == candidate
    assert result.canonical_path == Path(sys.executable).resolve()
    assert result.source == "workspace_venv"
    completed = subprocess.run(
        [str(result.path), "-c", "import json,sys; print(json.dumps({'prefix':sys.prefix,'base_prefix':sys.base_prefix}))"],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    runtime = json.loads(completed.stdout)
    assert Path(runtime["prefix"]) == environment
    assert runtime["prefix"] != runtime["base_prefix"]


@pytest.mark.unit
def test_current_interpreter_is_fallback_when_workspace_has_no_venv(tmp_path):
    result = resolve_interpreter(tmp_path)

    assert result.path == Path(os.path.abspath(sys.executable))
    assert result.canonical_path == Path(sys.executable).resolve()
    assert result.source == "current_interpreter"


@pytest.mark.unit
def test_missing_explicit_interpreter_is_rejected(tmp_path):
    with pytest.raises(FileNotFoundError, match="does not exist"):
        resolve_interpreter(tmp_path, "missing/python")


@pytest.mark.unit
def test_non_executable_explicit_interpreter_is_rejected(tmp_path):
    candidate = tmp_path / "python"
    candidate.write_text("placeholder")

    with pytest.raises(PermissionError, match="not executable"):
        resolve_interpreter(tmp_path, candidate)


def _metadata_policy(workspace: Path, interpreter, package: str, *, permission=None):
    return ProcessPolicy(
        workspace_root=workspace,
        allowed_cwd_roots=(workspace,),
        executable_argv_allowlist={
            str(interpreter.canonical_path): [["-c", _METADATA_PROBE, package]],
        },
        allowed_environment_keys=frozenset(),
        permission_check=permission or (lambda _: PermissionDecision(True, "allowed")),
    )


@pytest.mark.integration
def test_dependency_metadata_probe_passes_for_installed_package(tmp_path):
    interpreter = resolve_interpreter(tmp_path, sys.executable)

    result = check_dependency(
        interpreter,
        "pytest",
        ">=8,<10",
        process_policy=_metadata_policy(tmp_path, interpreter, "pytest"),
    )

    assert result.status == "passed"
    assert result.reason_code == "version_satisfied"
    assert result.installed
    assert result.interpreter_prefix


@pytest.mark.integration
def test_dependency_metadata_probe_reports_missing_pytest_from_isolated_venv(tmp_path):
    environment = tmp_path / "venv"
    venv.EnvBuilder(with_pip=False, symlinks=(os.name != "nt")).create(environment)
    executable = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    interpreter = resolve_interpreter(tmp_path, executable)
    package = "pytest"

    result = check_dependency(
        interpreter,
        package,
        ">=1",
        process_policy=_metadata_policy(tmp_path, interpreter, package),
    )

    assert (result.status, result.reason_code) == ("failed", "package_missing")
    assert result.installed is None
    assert Path(result.interpreter_prefix) == environment.resolve()


@pytest.mark.integration
def test_dependency_metadata_probe_rejects_version_outside_required_range(tmp_path):
    interpreter = resolve_interpreter(tmp_path, sys.executable)

    result = check_dependency(
        interpreter,
        "pytest",
        ">9999",
        process_policy=_metadata_policy(tmp_path, interpreter, "pytest"),
    )

    assert (result.status, result.reason_code) == ("failed", "version_out_of_range")


@pytest.mark.unit
def test_dependency_timeout_is_reported_with_cause(tmp_path, monkeypatch):
    interpreter = resolve_interpreter(tmp_path, sys.executable)
    package = "pytest"
    monkeypatch.setattr(
        "engine.preflight.run_process",
        lambda request, policy: ProcessResult("timed_out", "timeout", None, "", False),
    )

    result = check_dependency(
        interpreter,
        package,
        ">=8",
        process_policy=_metadata_policy(tmp_path, interpreter, package),
        timeout_seconds=0.01,
    )

    assert (result.status, result.reason_code, result.detail) == (
        "blocked_environment",
        "probe_timeout",
        "timeout",
    )


@pytest.mark.unit
def test_irrelevant_chroma_dependency_is_not_applicable_without_execution(tmp_path, monkeypatch):
    interpreter = resolve_interpreter(tmp_path, sys.executable)
    monkeypatch.setattr("engine.preflight.run_process", lambda *args, **kwargs: pytest.fail("probe must not run"))

    result = check_dependency(
        interpreter,
        "chromadb",
        ">=0.5,<2",
        process_policy=_metadata_policy(tmp_path, interpreter, "chromadb"),
        applicable=False,
    )

    assert (result.status, result.reason_code) == ("not_applicable", "capability_not_required")


@pytest.mark.unit
def test_dependency_probe_denies_missing_process_permission(tmp_path):
    interpreter = resolve_interpreter(tmp_path, sys.executable)
    package = "pytest"
    policy = _metadata_policy(
        tmp_path,
        interpreter,
        package,
        permission=lambda _: PermissionDecision(False, "explicit_deny"),
    )

    result = check_dependency(interpreter, package, ">=8", process_policy=policy)

    assert (result.status, result.reason_code, result.detail) == (
        "blocked_environment",
        "process_policy_denied",
        "policy_denied",
    )


@pytest.mark.unit
def test_dependency_probe_rejects_invalid_versions_and_untrusted_package_names(tmp_path):
    interpreter = resolve_interpreter(tmp_path, sys.executable)
    package = "pytest"
    policy = _metadata_policy(tmp_path, interpreter, package)

    invalid_version = check_dependency(interpreter, package, ">=8.0rc1", process_policy=policy)
    invalid_package = check_dependency(interpreter, "pytest; import os", ">=8", process_policy=policy)

    assert (invalid_version.status, invalid_version.reason_code) == ("unknown", "unsupported_version_specifier")
    assert (invalid_package.status, invalid_package.reason_code) == ("unknown", "invalid_input")


@pytest.mark.integration
def test_dependency_probe_uses_selected_venv_and_preserves_prefix(tmp_path):
    venv_path = tmp_path / "venv"
    venv.EnvBuilder(with_pip=False).create(venv_path)
    interpreter = resolve_interpreter(tmp_path, venv_path / "bin" / "python")
    package = "rig-build-definitely-not-installed"

    result = check_dependency(
        interpreter,
        package,
        ">=1",
        process_policy=_metadata_policy(tmp_path, interpreter, package),
    )

    assert result.reason_code == "package_missing"
    assert Path(result.interpreter_prefix) == venv_path.resolve()


def _environment_entry(workspace: Path, *, env_id="runtime-py", purpose="runtime", fingerprint=None, python_version="3.15.2", path=None):
    environment = path or workspace / env_id
    if not environment.exists():
        venv.EnvBuilder(with_pip=False, symlinks=(os.name != "nt")).create(environment)
    interpreter = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    return {
        "id": env_id,
        "purpose": purpose,
        "path": str(environment),
        "interpreter": str(interpreter),
        "python_version": python_version,
        "dependency_fingerprint": fingerprint or hashlib.sha256(b"runtime-dependencies").hexdigest(),
    }, environment


@pytest.mark.unit
def test_matching_versioned_environment_is_reusable_without_mutation(tmp_path):
    fingerprint = hashlib.sha256(b"runtime-dependencies").hexdigest()
    entry, environment = _environment_entry(tmp_path, fingerprint=fingerprint)
    before = (environment / "pyvenv.cfg").read_bytes()

    result = select_development_environment(
        {"schema_version": "1.0.0", "environments": [entry]},
        tmp_path,
        purpose="runtime",
        python_version="3.15.2",
        dependency_fingerprint=fingerprint,
    )

    assert result.status == "reusable"
    assert result.environment_id == "runtime-py"
    assert result.interpreter.path == Path(entry["interpreter"])
    assert (environment / "pyvenv.cfg").read_bytes() == before


@pytest.mark.parametrize(
    ("python_version", "fingerprint"),
    [
        ("3.15.2", hashlib.sha256(b"new-dependencies").hexdigest()),
        ("3.14.1", hashlib.sha256(b"runtime-dependencies").hexdigest()),
    ],
)
@pytest.mark.unit
def test_dependency_or_python_mismatch_requires_separate_environment(tmp_path, python_version, fingerprint):
    registered, _ = _environment_entry(tmp_path)

    result = select_development_environment(
        {"schema_version": "1.0.0", "environments": [registered]},
        tmp_path,
        purpose="runtime",
        python_version=python_version,
        dependency_fingerprint=fingerprint,
    )

    assert (result.status, result.reason_code) == ("separate_environment_required", "environment_identity_mismatch")
    assert result.environment_id is None


@pytest.mark.unit
def test_missing_versioned_environment_is_blocked(tmp_path):
    fingerprint = hashlib.sha256(b"runtime-dependencies").hexdigest()
    environment = tmp_path / "missing-runtime"
    entry = {
        "id": "missing-runtime",
        "purpose": "runtime",
        "path": str(environment),
        "interpreter": str(environment / "bin" / "python"),
        "python_version": "3.15.2",
        "dependency_fingerprint": fingerprint,
    }

    result = select_development_environment(
        {"schema_version": "1.0.0", "environments": [entry]},
        tmp_path,
        purpose="runtime",
        python_version="3.15.2",
        dependency_fingerprint=fingerprint,
    )

    assert (result.status, result.reason_code) == ("blocked", "environment_missing")


@pytest.mark.unit
def test_runtime_and_experimental_environments_cannot_share_a_path(tmp_path):
    runtime, environment = _environment_entry(tmp_path, env_id="runtime", purpose="runtime")
    experimental, _ = _environment_entry(tmp_path, env_id="experimental", purpose="experimental", path=environment)

    result = select_development_environment(
        {"schema_version": "1.0.0", "environments": [runtime, experimental]},
        tmp_path,
        purpose="runtime",
        python_version="3.15.2",
        dependency_fingerprint=runtime["dependency_fingerprint"],
    )

    assert (result.status, result.reason_code) == ("failed", "runtime_experimental_path_collision")


@pytest.mark.unit
def test_multiple_matching_environments_are_not_selected_implicitly(tmp_path):
    fingerprint = hashlib.sha256(b"runtime-dependencies").hexdigest()
    first, _ = _environment_entry(tmp_path, env_id="runtime-one", fingerprint=fingerprint)
    second, _ = _environment_entry(tmp_path, env_id="runtime-two", fingerprint=fingerprint)

    result = select_development_environment(
        {"schema_version": "1.0.0", "environments": [first, second]},
        tmp_path,
        purpose="runtime",
        python_version="3.15.2",
        dependency_fingerprint=fingerprint,
    )

    assert (result.status, result.reason_code) == ("failed", "ambiguous_environment")


@pytest.mark.unit
def test_development_environment_manifest_rejects_out_of_workspace_paths(tmp_path):
    outside = tmp_path.parent / (tmp_path.name + "-outside")
    entry = {
        "id": "external",
        "purpose": "runtime",
        "path": str(outside),
        "interpreter": str(outside / "bin" / "python"),
        "python_version": "3.15.2",
        "dependency_fingerprint": hashlib.sha256(b"runtime-dependencies").hexdigest(),
    }

    result = select_development_environment(
        {"schema_version": "1.0.0", "environments": [entry]},
        tmp_path,
        purpose="runtime",
        python_version="3.15.2",
        dependency_fingerprint=entry["dependency_fingerprint"],
    )

    assert (result.status, result.reason_code) == ("failed", "environment_path_out_of_scope")

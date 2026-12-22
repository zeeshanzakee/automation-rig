"""Trusted host platform boundary; no agent-supplied capability switches.

Do not substitute a weaker lock, ACL or process containment implementation
for POSIX-specific security controls. Windows native parity is a distinct
reviewed backlog item, not something inferred from import success.
"""
from __future__ import annotations

import os
from pathlib import Path, PureWindowsPath
import platform
import stat


class NativePlatformUnavailable(ValueError):
    """Native effects require an independently verified platform backend."""


def native_effects_supported() -> bool:
    # Preserve existing POSIX execution paths and their own capability checks.
    # This predicate makes no claim that a particular sandbox is installed.
    return os.name == "posix"


def require_native_effects() -> None:
    if not native_effects_supported():
        raise NativePlatformUnavailable("platform_native_effects_unavailable")


def posix_locks():
    require_native_effects()
    import fcntl
    return fcntl


def is_windows() -> bool:
    return os.name == "nt"


def is_link_or_reparse(path: Path) -> bool:
    """Recognise Windows junctions and other reparse points, not just symlinks."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def portable_component(name: str) -> bool:
    return (isinstance(name, str) and bool(name)
            and not name.endswith((".", " "))
            and not PureWindowsPath(name).is_reserved()
            and not any(c in name for c in '\\/:*?"<>|')
            and all(ord(c) >= 32 for c in name))


def platform_status() -> dict:
    system = platform.system()
    return {
        "platform": system,
        "portable_monitoring": "supported_scope_requires_platform_ci",
        "native_effects": "existing_platform_checks_required" if native_effects_supported() else "blocked_unverified_backend",
        "candidate_isolation": "existing_macos_checks_required" if system == "Darwin" and native_effects_supported()
                               else "unverified_backend",
        "full_windows_regression": "pending",
    }

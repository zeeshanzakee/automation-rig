"""Interactive, provider-free trial in an independent local checkout and runtime."""
import getpass
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from datetime import date

from engine import project_native as native
from engine.ci_parallel import checkout, identity
from engine.registry import ROOT
from engine.retained_continuation import require
from engine.runtime_paths import shared_state_root, shared_state_database, runtime_grant_path
from engine.web_controller import run_action

BRIEF = "Build an Equipment Desk app. Schedule equipment reservations. Use midnight. Print a Booking slip."
WORKSPACE = "desk-29"


def confirm(value, prompt):
    print(json.dumps(value, indent=2))
    require(input("Type "+prompt+" to continue, or press Return to stop > ") == prompt, "owner_stopped")


def trial():
    """Only called in the fresh disposable clone. No shared grants or project state."""
    work = ROOT.parent
    require(ROOT.name == "source" and work.name.startswith("rig-trial-") and
            work.stat().st_uid == os.geteuid() and not work.stat().st_mode & 0o077
            and Path.home().resolve() == work/"home" and shared_state_root(ROOT) == work/"state"
            and not any((work/"state").iterdir()) and not native.git(ROOT, "remote")
            and native.verify_checkout(ROOT, native.git_text(ROOT, "rev-parse", "HEAD")),
            "fresh_trial_required")
    os.umask(0o077)
    owner = getpass.getuser()
    native.owner_required(owner)
    inventory = dict(version="1.0.0", grants=[], authorization=dict(authorizing_party="human_operator",
        authorized_on=date.today().isoformat(), authorization_record="Local trial setup by "+owner,
        purpose="Empty inventory for a single disposable local trial. Each goal requires separate approval.",
        exclusions=["provider use", "production", "background services", "remote publication"]))
    confirm(inventory,"INITIALISE")
    path = runtime_grant_path(ROOT)
    path.parent.mkdir(mode=0o700, parents=True)
    with path.open("x") as handle:
        json.dump(inventory, handle)
    db = shared_state_database(ROOT)
    db.parent.mkdir(mode=0o700)
    native.ExecutionStateStore(db)
    native.ApprovalStore(db.parent/"approvals.db")
    request = dict(workspace=WORKSPACE, operation="create", branches=[], port=None, advance=True, idea=BRIEF)
    plan = run_action(ROOT, "local-preview", request)
    confirm(plan, "BUILD")
    result = run_action(ROOT, "local-apply", dict(request, ticket=plan["ticket"]))
    require(result["status"] == "activation_review_required", "check_trial_receipts")
    args = dict(workspace=WORKSPACE, session=result["session_id"])
    check = run_action(ROOT, "local-review", args)
    require(check["promotion"] == result["promotion"], "changed_review")
    confirm(check, "ACTIVATE")
    release = run_action(ROOT, "local-promote", dict(args, promotion=check["promotion"]))
    print(json.dumps(release, indent=2))
    require(release["status"] == "activated" and release["main_changed"], "check_trial_receipts")
    if input("Type SERVE for a temporary loopback server on port 9488 or Return to finish > ") == "SERVE":
        subprocess.run([sys.executable, "-m", "engine.local_mac", "serve", WORKSPACE, "--port", "9488"],
                       cwd=ROOT, check=True)


def main():
    require(sys.stdin.isatty() and sys.stdout.isatty() and sys.platform in ("darwin","linux"),
            "interactive_posix_terminal_required")
    if sys.argv[1:] == ["--child"]:
        trial()
        return
    require(len(sys.argv) == 1, "unexpected_options")
    before = identity(ROOT)
    require(native.verify_checkout(ROOT, before["commit"]), "clean_controller_required")
    work = Path(tempfile.mkdtemp(prefix="rig-trial-")).resolve()
    source, env = checkout(ROOT, work, before["commit"], before["tree"])
    # Stable owner identity with an otherwise credential-free child environment.
    env["LOGNAME"] = getpass.getuser()
    print("Private disposable trial directory", work, flush=True)
    print("Use only synthetic data. Keep the directory private until evidence review.", flush=True)
    subprocess.run([sys.executable, "-m", "engine.local_trial", "--child"], env=env, cwd=source, check=True)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, RuntimeError, EOFError, subprocess.SubprocessError) as exc:
        print("Trial stopped.", str(exc) if isinstance(exc, ValueError) else type(exc).__name__)
        sys.exit(1)

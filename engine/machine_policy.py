"""Checkout-bound, non-secret host settings. This module issues no authority."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import time

from engine.runtime_paths import shared_state_root

ROOT = Path(__file__).resolve().parents[1]
AUTH = "RIG_CODEX_AUTH_HOME"
NODE = "RIG_CODEX_NODE_EXECUTABLE"
DEFAULT = {"version": 1, "session_seconds": 172800, "reserve_seconds": 30,
           "default_seconds": 300, "agents": {}, "models": {}, "tasks": {},
           "max_input_tokens": 30000, "max_output_tokens": 12000, "host": {}}
_SESSION = re.compile(r"[a-zA-Z0-9_-]{1,100}")



def _require(ok, reason="machine_policy_invalid"):
    if not ok:
        raise ValueError(reason)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def _regular(path, *, directory=False):
    from engine.platform_support import require_native_effects
    require_native_effects()
    info = path.lstat()
    _require(path.resolve(strict=True) == path and info.st_uid == os.geteuid()
             and not info.st_mode & 0o077
             and (stat.S_ISDIR(info.st_mode) if directory else
                  stat.S_ISREG(info.st_mode) and info.st_nlink == 1),
             "private_machine_settings_required")


def _private_json(path):
    from engine.structured_host import private_json
    _regular(path)
    return private_json(path)


def _location(root):
    return shared_state_root(root) / "machine-policy" / (_digest(str(Path(root).resolve()))+".json")


def _validate(v, root):
    from engine.model_routing import AGENTS
    # Keep existing records and their fingerprints byte-for-byte compatible.
    _require(type(v) is dict and v.keys() - {"coding_api_credentials"} == DEFAULT.keys())
    if "coding_api_credentials" in v:
        _require(v["coding_api_credentials"] in ("disabled", "macos_keychain"))
    for key, maximum in (("version", 1), ("session_seconds", 172800),
                         ("reserve_seconds", 3600), ("default_seconds", 18000),
                         ("max_input_tokens", 30000), ("max_output_tokens", 12000)):
        _require(type(v[key]) is int and 1 <= v[key] <= maximum)
    _require(v["reserve_seconds"] < v["session_seconds"], "machine_session_too_short")
    for group in ("agents", "models", "tasks"):
        _require(type(v[group]) is dict and len(v[group]) <= 250)
        for name, seconds in v[group].items():
            _require(type(name) is str and type(seconds) is int and 1 <= seconds <= 18000)
            if group == "agents":
                _require(name in AGENTS)
            elif group == "tasks":
                _require(re.fullmatch(r"RIG-[0-9]{4}\.[0-9]+", name))
            else:
                providers = json.loads((Path(root)/"config/providers.json").read_text())["providers"]
                _require(any(name in p.get("models", {}) for p in providers.values()))
    _require(type(v["host"]) is dict and set(v["host"]) <= {AUTH, NODE})
    for key, value in v["host"].items():
        _require(type(value) is str and 1 <= len(value) <= 2048 and value.isprintable())
        path = Path(value)
        _require(path.is_absolute() and str(path) == value and ".." not in path.parts)
        state = shared_state_root(root)
        _require(not any(path.is_relative_to(p) or p.is_relative_to(path) for p in (Path(root).resolve(),state))
                 and not any((p/".git").exists() for p in (path,*path.parents)),
                 "host_reference_overlaps_protected_root")
    return v


def _read(root):
    path = _location(root)
    if not (path.parent.exists() or path.parent.is_symlink()):
        return None
    _regular(path.parent, directory=True)
    st = path.parent.parent.lstat()
    _require(st.st_uid == os.geteuid() and not st.st_mode & 0o022,"unsafe_shared_state")
    if not (path.exists() or path.is_symlink()):
        return None
    record = _private_json(path)
    _require(type(record) is dict and set(record) == {"revision","effective","previous","reviewed_inputs"}
             and isinstance(record["reviewed_inputs"],str)
             and re.fullmatch("[a-f0-9]{64}",record["reviewed_inputs"])
             and type(record["revision"]) is int and record["revision"] >= 1)
    _validate(record["effective"],root)
    if record["previous"] is not None:
        _validate(record["previous"],root)
    return record


def _inputs(root, settings):
    """Read the policy and inventory identity, never authentication bytes."""
    state = shared_state_root(root)
    inventory = state / "model-inventory.json"
    identity = state / "machine-id"
    # A migrated setting takes precedence. An unpersisted environment path
    # still contributes to the fingerprint, so changing it invalidates a plan.
    files = {key:settings["host"].get(key, os.environ.get(key)) for key in (AUTH,NODE)}
    files["cli"] = shutil.which("codex")
    for key, path in (("inventory",inventory),("machine",identity)):
        if path.exists() or path.is_symlink():
            _regular(path)
            _require(path.stat().st_size <= 1048576)
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK),"rb") as f:
                st=os.fstat(f.fileno())
                _require(os.path.samestat(st,path.lstat()) and stat.S_ISREG(st.st_mode)
                         and st.st_uid == os.geteuid() and st.st_nlink == 1 and not st.st_mode & 0o077)
                data=f.read(1048577)
                _require(len(data) == st.st_size <= 1048576)
                files[key]=hashlib.sha256(data).hexdigest()
    return files


def resolve(root=ROOT):
    """A missing profile retains the pre-existing host workflow."""
    record = _read(root)
    if record is None:
        return None
    settings = record["effective"]
    host = settings["host"]
    for key, saved in host.items():
        supplied = os.environ.get(key)
        if supplied:
            _require(Path(supplied).is_absolute() and str(Path(supplied).resolve()) == saved,
                     "machine_host_reference_changed")
        _require(Path(saved).resolve() == Path(saved),"machine_host_reference_changed")
    inputs = _digest(_inputs(root,settings))
    binding = _digest({"root":str(Path(root).resolve()), "revision":record["revision"],
                       "settings":settings, "machine_files":inputs})
    return {"revision":record["revision"], "settings":settings, "fingerprint":binding,
            "inputs_changed":inputs!=record["reviewed_inputs"]}


def verify_binding(root, envelope):
    current = resolve(root)
    _require(envelope.get("machine_policy_fingerprint") ==
             (current["fingerprint"] if current else None), "machine_policy_changed")
    if current:
        _require(envelope["limits"]["max_duration_seconds"] <= current["settings"]["session_seconds"],
                 "machine_duration_exceeded")


def host_reference(root, key):
    _require(key in {AUTH,NODE})
    current = resolve(root)
    if current and key in current["settings"]["host"]:
        return current["settings"]["host"][key]
    return os.environ.get(key)


def timeout(policy, agent, model, task):
    s = policy["settings"]
    return s["tasks"].get(task, s["agents"].get(agent, s["models"].get(model, s["default_seconds"])))


def check_budget(policy, agent, model, task, budget, *, session_remaining=None):
    """A setting can restrict an invocation, never expand the approved limits."""
    if policy is None:
        return
    values = policy["settings"]
    seconds = budget["timeout_seconds"]
    _require(type(seconds) is int and 1 <= seconds <= timeout(policy,agent,model,task),
             "machine_invocation_timeout_exceeded")
    for key in ("max_input_tokens","max_output_tokens"):
        _require(type(budget[key]) is int and 1 <= budget[key] <= values[key],
                 "machine_token_limit_exceeded")
    if session_remaining is not None:
        _require(session_remaining >= seconds + values["reserve_seconds"], "machine_session_too_short")


def verify_coding_route(root, task, route):
    """Recompute selection against the current private inventory and trusted task."""
    from engine.model_routing import load_machine_models
    from engine.operational_commission import route_stories
    try:
        config = json.loads((Path(root)/"config/providers.json").read_text())
        rules = json.loads((Path(root)/"config/model-routing.json").read_text())
        inventory = _private_json(shared_state_root(root)/"model-inventory.json")
        choices = tuple(m for m in load_machine_models(inventory,config)
                        if m.provider == "openai" and m.transport == "cli"
                        and m.billing == "subscription" and "coding" in m.capabilities)
        requested = route["invocation_budget"]
        actual = route_stories([task],rules,choices,input_tokens=requested["max_input_tokens"],
                               output_tokens=requested["max_output_tokens"],
                               seconds=requested["timeout_seconds"])[task["id"]]
        _require(_digest(actual) == _digest(route))
    except (OSError,TypeError,KeyError,ValueError,RuntimeError):
        raise ValueError("machine_coding_route_changed") from None


def check_coding_launch(root, reviewed, payload, session):
    """Use the earlier of the original expiry and the non-resettable session limit."""
    _require(resolve(root) == reviewed,"machine_policy_changed")
    if not reviewed:
        return
    remaining = None
    if session:
        store, key = session
        row = store.session_snapshot(key)
        limits = store._session_check(row)
        end = min(row["expires_at"], row["started_at"] + limits["max_duration_seconds"])
        remaining = end - time.time()
    check_budget(reviewed,"idris",payload["model"],payload["task_id"],payload["budget"],
                 session_remaining=remaining)


def _redacted(v):
    return {**v,"host":{key:"configured" for key in v["host"]}}


def _migrate(root):
    from engine.candidate_isolation import provider_auth_home_ready
    raw = os.environ.get(AUTH)
    auth = provider_auth_home_ready(raw)
    _require(auth is not None and (auth/"auth.json").lstat().st_nlink==1,
             "dedicated_private_auth_home_required")
    node = Path(os.environ.get(NODE, ""))
    _require(node.is_absolute() and node.is_file() and os.access(node,os.X_OK),
             "candidate_node_executable_unavailable")
    return {AUTH:str(auth),NODE:str(node.resolve(strict=True))}


def change(root, action, updates=None, confirm=None):
    """No write without the exact digest. Rollback creates a new revision."""
    from engine.backlog import _atomic_write, _backlog_lock
    from engine.platform_support import require_native_effects
    require_native_effects()
    path = _location(root)
    before = _read(root)
    _require(action in {"setup","set","rollback","migrate"})
    _require((action != "setup" or not before) and (before or action in {"setup","migrate"}),
             "settings_already_present_or_missing")
    old = before["effective"] if before else None
    new = json.loads(json.dumps(old or DEFAULT))
    if action == "rollback":
        _require(before["previous"] is not None and not updates, "rollback_unavailable")
        new = before["previous"]
    elif action == "migrate":
        _require(not updates)
        new["host"] = _migrate(root)
    else:
        for key, value in (updates or {}).items():
            _require((key in DEFAULT or key == "coding_api_credentials") and key not in {"host","version"})
            if key in {"agents","models","tasks"}:
                _require(type(value) is dict)
                new[key].update(value)
            else:
                new[key] = value
    _validate(new,root)
    inputs = _digest(_inputs(root,new))
    _require(not before or old != new or inputs!=before["reviewed_inputs"], "settings_unchanged")
    record = {"revision":1 + (before["revision"] if before else 0),
              "effective":new, "previous":old, "reviewed_inputs":inputs}
    digest = _digest([str(path),action,before,record,inputs])
    review = {"status":"review_required","revision":record["revision"],"settings":_redacted(new),
              "action":action, "digest":digest, "provider_invocations":0, "authority_issued":False}
    if confirm is None:
        return review
    _require(confirm == digest,"reviewed_settings_changed")
    path.parent.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # The shared state root may be readable, but it must never be writable by others.
    st = path.parent.parent.lstat()
    _require(st.st_uid == os.geteuid() and not st.st_mode & 0o022,"unsafe_shared_state")
    path.parent.mkdir(mode=0o700,exist_ok=True)
    _regular(path.parent,directory=True)
    with _backlog_lock(path.with_suffix(".lock")):
        _require(_read(root) == before and _digest(_inputs(root,new))==inputs,"reviewed_settings_changed")
        _atomic_write(path,(json.dumps(record,indent=2)+"\n").encode())
    return {**review,"status":"saved"}


def _sessions(root, now):
    """Metadata only. No approval load, state mutation, grant renewal, or resumption."""
    plans = shared_state_root(root)/"plans"
    if not plans.exists() and not plans.is_symlink():
        return []
    _regular(plans, directory=True)
    result = []
    for folder in sorted(plans.iterdir()):
        if not _SESSION.fullmatch(folder.name) or not folder.is_dir():
            continue
        try:
            _regular(folder, directory=True)
            env = _private_json(folder/"session.json")
            _require(env["session_id"]==folder.name and env["authority_role"]=="session")
            expires = datetime.fromisoformat(env["expires_at"])
            _require(expires.tzinfo is not None)
            verify_binding(root,env)
            phase = "expired" if expires<=now else "requires_authority_check"
            result.append({"session":folder.name, "state":phase,"expires_at":expires.isoformat()})
        except (OSError,ValueError,KeyError,TypeError,RuntimeError):
            result.append({"session":folder.name,"state":"invalid_or_changed"})
    return result


def inspect(root=ROOT):
    from engine.candidate_isolation import provider_auth_home_ready
    from engine.platform_support import native_effects_supported
    if not native_effects_supported():
        return {"status":"native_host_unavailable","provider_invocations":0}
    state = shared_state_root(root)
    policy = resolve(root)
    auth = host_reference(root, AUTH)
    credential = "not_configured"
    if auth:
        path=Path(auth)/"auth.json"
        if not path.exists() and not path.is_symlink():
            credential = "missing"
        elif provider_auth_home_ready(auth) is None or path.lstat().st_nlink!=1:
            credential = "unsafe"
        else:
            credential = "private_metadata_only"
    return {"status":"configured" if policy else "unconfigured", "authority_issued":False,
            "revision":policy["revision"] if policy else None,
            "fingerprint":policy["fingerprint"] if policy else None,
            "settings":_redacted(policy["settings"]) if policy else None,
            "inputs_changed":policy["inputs_changed"] if policy else None,
            "timeout_precedence":["task","agent","model","default"],
            "host_origin":{k:("migrated" if policy and k in policy["settings"]["host"]
                              else "environment" if os.environ.get(k) else "unset") for k in (AUTH,NODE)},
            "sessions":_sessions(root,datetime.now(timezone.utc)),
            "credential":credential, "authentication":"unverified",
            "provider_invocations":0, "cli_found":bool(shutil.which("codex")),
            "state_db_present":(state/"state/rig.db").is_file(),
            "approval_db_present":(state/"state/approvals.db").is_file(),
            "inventory_present":(state/"model-inventory.json").is_file(),
            "machine_identity_present":(state/"machine-id").is_file()}


def locations(root, session_id=None):
    """Explicit local-only view. Never disclose authentication paths or secret bytes."""
    state = shared_state_root(root)
    from engine.runtime_paths import shared_state_database
    db = shared_state_database(root)
    from engine.vector import _read_config, _read_embedding_config
    _require(Path(root).resolve()==ROOT, "trusted_runtime_required")
    config = _read_config()
    model = _read_embedding_config()
    from engine.local_intent import descriptor, MODEL
    monitor = json.loads((root/"monitoring/config.json").read_text())
    cli = shutil.which("codex")
    output = {"controller":str(root), "interpreter":sys.executable,
              "cli":str(Path(cli).resolve()) if cli else None,
              "settings":str(_location(root)), "model_inventory":str(state/"model-inventory.json"),
              "machine_identity_file":str(state/"machine-id"),
              "state_db":str(db),"approval_db":str(db.parent/"approvals.db"),"usage_db":str(db),
              "dashboard_port":monitor["port"], "connectivity":"not_checked",
              "local_matching":{"model":MODEL, "metadata_found":descriptor() is not None,
                                "worker_checked":False, "remote_fallback":False},
              "vector":{"mode":config["mode"],"host":config.get("host"),"port":config.get("port"),
                        "collection_pattern":"project_<scope>","embedding":model["model_id"],
                        "version":model["version"],"dimension":model["dimension"]},
              "authority_issued":False,"provider_invocations":0}
    if session_id is not None:
        _require(_SESSION.fullmatch(session_id),"invalid_session_id")
        selected=next((v for v in _sessions(root,datetime.now(timezone.utc)) if v["session"]==session_id),None)
        _require(selected and selected["state"]!="invalid_or_changed","session_missing_or_changed")
        output["session"]={**selected,"path":str(state/"plans"/session_id/"session.json")}
    return output


class _Arguments(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally echoes unknown flags and their values verbatim.
        self.exit(2, "Invalid machine policy arguments. Run with --help.\n")


def main(argv=None):
    parser=_Arguments(description=__doc__)
    commands=parser.add_subparsers(dest="action",required=True)
    commands.add_parser("locations").add_argument("--session")
    for key in ("inspect","validate","setup","set","migrate","rollback"):
        cmd=commands.add_parser(key)
        if key in {"setup","set"}:
            cmd.add_argument("--coding-api-credentials", choices=("disabled", "macos_keychain"))
            for name in ("session_seconds","reserve_seconds","default_seconds","max_input_tokens","max_output_tokens"):
                cmd.add_argument("--"+name.replace("_","-"),type=int)
            for name in ("agents","models","tasks"):
                cmd.add_argument("--"+name[:-1],dest=name,action="append",nargs=2,metavar=("NAME","SECONDS"))
        if key not in {"inspect","validate"}:
            cmd.add_argument("--confirm")
    values=vars(parser.parse_args(argv))
    action=values.pop("action")
    try:
        if action=="locations":
            result=locations(ROOT,values["session"])
        elif action in {"inspect","validate"}:
            result=inspect(ROOT)
            if action=="validate" and (result["status"]!="configured" or result["inputs_changed"]
                                       or result.get("credential") in {"unsafe","missing"}):
                print(json.dumps(result,indent=2))
                return 2
        else:
            confirm=values.pop("confirm")
            updates={k:v for k,v in values.items() if v is not None}
            for name in ("agents","models","tasks"):
                if name in updates:
                    pairs=updates[name]
                    updates[name]={k:int(v) for k,v in pairs}
                    _require(len(pairs)==len(updates[name]),"duplicate_policy_selector")
            result=change(ROOT,action,updates,confirm)
        print(json.dumps(result,indent=2))
        return 0
    except (KeyError,ValueError,TypeError,RuntimeError,OSError) as exc:
        reason=str(exc) if type(exc) is ValueError and re.fullmatch(r"[a-z_]{3,80}", str(exc)) else "machine_policy_invalid"
        print(json.dumps({"status":"blocked","reason":reason,"provider_invocations":0}))
        return 2


if __name__=="__main__":
    raise SystemExit(main())

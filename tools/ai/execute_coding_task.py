"""Scoped coding tool; all provider calls pass through the central gateway."""

from __future__ import annotations

from datetime import datetime, timezone
from contextlib import contextmanager, ExitStack
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import uuid
from typing import Any, Mapping

from engine.ai_gateway import AIGateway, GatewayResult
from engine.budgets import DurableBudgetStore
from engine.approvals import ApprovalStore
from engine.candidate_isolation import (
    CODEX_PROVIDER_DESTINATIONS,
    MacOSCandidateIsolation,
    provider_auth_home_ready,
)
from engine.dispatch import ROOT
from engine.permissions import PermissionDecision
from engine.process import ProcessPolicy
from engine.usage import UsageLedger
from engine.runtime_paths import shared_state_database, shared_state_root
from providers.openai_responses import OpenAIResponsesAdapter
from providers.codex_cli import CodexCLIAdapter
from providers.selection import select_coding_transport


_OUTPUT_SCHEMA_PATH = ROOT / "contracts/ai-execute_coding_task-output.v1.schema.json"
_INPUT_SCHEMA = {"type": "object", "properties": {"prompt": {"type": "string"}},
                 "required": ["prompt"], "additionalProperties": False}


# Both shapes are valid at the transport boundary for historical compatibility.
# The trusted native v2 prompt decides which operation is admissible per file.
_CHANGE_BASE={"path":{"type":"string"},"previous_sha256":{"type":["string","null"]}}
def _change_shape(extra):
    return {"type":"object","properties":{**_CHANGE_BASE,**extra},
            "required":[*_CHANGE_BASE,*extra],"additionalProperties":False}

PROPOSAL_SCHEMA={"type":"object","properties":{
    "changes":{"type":"array","items":{"anyOf":[
        _change_shape({"content":{"type":"string"}}),
        _change_shape({"edits":{"type":"array","items":{"type":"object",
            "properties":{"before":{"type":"string"},"after":{"type":"string"}},
            "required":["before","after"],"additionalProperties":False}}}),
        _change_shape({"append":{"type":"string"}})]}},
    "summary":{"type":"string"}},"required":["changes","summary"],"additionalProperties":False}


def proposal_prompt(prompt, files):
    """Construct the same structured request for preview and execution."""
    try:
        task=json.loads(prompt)
    except (ValueError,TypeError):
        task={"task":prompt}
    if not isinstance(task,dict):task={"task":prompt}
    context_files={}
    if "source_context" in task:
        context_files={entry["path"]:entry for entry in task["source_context"]["files"]}
        if any(file["path"] not in context_files or context_files[file["path"]]["sha256"]!=file["previous_sha256"] for file in files):
            raise ValueError("coding_context_edit_state_changed")
    if task.get('proposal_contract_version')==2:
        files=[{**file,"operation":('create' if not file['exists'] else
            'append' if context_files[file['path']]['kind']=='python_append_only' else 'anchored_edits')} for file in files]
        instruction=("Return JSON changes. New files: content and null previous_sha256. Existing files: copy previous_sha256; "
            "use edits=[{before,after}] with exact, nonempty, unique, nonoverlapping anchors from supplied source; "
            "empty after deletes the anchor. For append-only files return append (include necessary leading newline); "
            "do not replace existing files or invent omitted source. Preserve unrelated code and existing tests. "
            "Include required test source as proposed changes only when its path is in edit_scope. Do not execute commands, write files directly or run tests; Noah runs tests. Return empty changes with reason if unable.")
    else:
        instruction=("Return a nonempty changes array with full UTF-8 file contents. "
            "For a new file use previous_sha256 null; for an existing file copy the supplied hash. "
            "Do not write files or run tests yourself: the trusted Rig publishes the proposal and Noah runs tests. "
            "If unable to implement, return an empty changes array and explain in summary; the task will stop.")
    task['proposal_contract']={"instruction":instruction,"files":files}
    return json.dumps(task,ensure_ascii=False,separators=(",",":"))


def _reconstruct_edit(worktree, relative, original, change, entry):
    """Reconstruct bounded bytes against pinned preimage; no fuzzy patch application."""
    from engine.publish_preflight import SECRET
    if original[2] is None:
        if set(change)!={'path','previous_sha256','content'} or not isinstance(change['content'],str):
            raise ValueError('provider_change_content_invalid')
        encoded=change['content'].encode('utf-8')
    else:
        with _edit_parent(worktree,relative) as (parent,name,identities):
            if identities!=original[0]:raise ValueError('source_changed_during_invocation')
            fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=parent)
            with os.fdopen(fd,'rb') as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):raise ValueError('source_changed_during_invocation')
                raw=stream.read(262145)
        if len(raw)>262144 or hashlib.sha256(raw).hexdigest()!=original[2]:
            raise ValueError('source_changed_during_invocation')
        text=raw.decode('utf-8')
        if entry['kind']=='python_append_only':
            if set(change)!={'path','previous_sha256','append'} or not isinstance(change['append'],str) or not change['append'].startswith('\n'):
                raise ValueError('provider_append_invalid')
            encoded=(text+change['append']).encode('utf-8')
        else:
            if set(change)!={'path','previous_sha256','edits'} or not isinstance(change['edits'],list) or not 1<=len(change['edits'])<=64:
                raise ValueError('provider_anchored_edits_required')
            ranges=[]
            disclosed=([v['text'] for v in entry['content']['spans']] if entry['kind']=='python_symbols' else [entry['content']])
            for edit in change['edits']:
                if not isinstance(edit,Mapping) or set(edit)!={'before','after'}:raise ValueError('provider_anchor_invalid')
                before,after=edit['before'],edit['after']
                if (not isinstance(before,str) or not before or not isinstance(after,str) or before==after
                        or not any(before in span for span in disclosed) or text.count(before)!=1):
                    raise ValueError('provider_anchor_invalid')
                pos=text.index(before)
                # str.count ignores overlapping occurrences; check those too.
                if text.find(before,pos+1)!=-1:raise ValueError('provider_anchor_invalid')
                ranges.append((pos,pos+len(before),after))
            ranges.sort()
            if any(prev[1]>curr[0] for prev,curr in zip(ranges,ranges[1:])):raise ValueError('provider_anchor_overlap')
            for start,end,after in reversed(ranges):text=text[:start]+after+text[end:]
            encoded=text.encode('utf-8')
    if len(encoded)>262144 or SECRET.search(encoded) or b'\0' in encoded:raise ValueError('provider_postimage_invalid')
    if relative.endswith('.py'):
        try:compile(encoded,relative,'exec')
        except (ValueError,SyntaxError):raise ValueError('provider_python_syntax_invalid') from None
    return encoded


def _path_in_worktree(worktree: Path, relative: object) -> Path | None:
    if (not isinstance(relative, str) or not relative or "\\" in relative or "\x00" in relative):
        return None
    candidate = Path(relative)
    if candidate.is_absolute() or ".." in candidate.parts or "." in candidate.parts:
        return None
    current = worktree
    for part in candidate.parts:
        current = current / part
        if current.is_symlink():
            return None
    parent = current.parent.resolve(strict=False)
    if not parent.is_relative_to(worktree):
        return None
    if any(not ancestor.is_dir() for ancestor in current.parents
           if ancestor != worktree and ancestor.is_relative_to(worktree) and ancestor.exists()):
        return None
    resolved = parent / current.name
    if resolved.exists() and (resolved.is_symlink() or not resolved.is_file()):
        return None
    return resolved


@contextmanager
def _edit_parent(worktree: Path, relative: str, *, create: bool = False):
    """Pin a validated parent without following a replaced directory link."""
    if worktree.is_symlink() or worktree.resolve(strict=True) != worktree:
        raise ValueError("worktree_changed")
    if _path_in_worktree(worktree, relative) is None:
        raise ValueError("edit_path_changed")
    descriptors = []
    try:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        descriptors.append(os.open(worktree, flags))
        for part in Path(relative).parts[:-1]:
            if create:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=descriptors[-1])
                except FileExistsError:
                    pass
            descriptors.append(os.open(part, flags, dir_fd=descriptors[-1]))
        identities = tuple((os.fstat(fd).st_dev, os.fstat(fd).st_ino) for fd in descriptors)
        yield descriptors[-1], Path(relative).name, identities
    finally:
        for fd in reversed(descriptors):
            os.close(fd)


def _edit_state(worktree: Path, relative: str):
    with _edit_parent(worktree, relative) as (parent, name, identities):
        identity = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        except FileNotFoundError:
            file_identity, digest, mode = None, None, 0o644
        else:
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError("edit_file_not_regular")
                hasher = hashlib.sha256()
                for chunk in iter(lambda: stream.read(65536), b""):
                    hasher.update(chunk)
                if identity(info) != identity(os.fstat(stream.fileno())):
                    raise ValueError("edit_file_changed_while_reading")
                file_identity, digest, mode = identity(info), hasher.hexdigest(), info.st_mode & 0o777
        # A descriptor can remain valid after its directory has moved. Check the
        # current pathname binding again after the read, including absent files.
        with _edit_parent(worktree, relative) as (fresh_parent, fresh_name, fresh_identities):
            if fresh_identities != identities:
                raise ValueError("edit_parent_changed_while_reading")
            try:
                linked_identity = identity(os.stat(fresh_name, dir_fd=fresh_parent, follow_symlinks=False))
            except FileNotFoundError:
                linked_identity = None
            if linked_identity != file_identity:
                raise ValueError("edit_file_changed_while_reading")
        return identities, file_identity, digest, mode


def _edit_unchanged(worktree: Path, relative: str, expected) -> bool:
    try:
        return _edit_state(worktree, relative) == expected
    except (OSError, RuntimeError, ValueError):
        return False


def _approval_check(approval_store: ApprovalStore | None, expected_principal: str):
    def check(approval_id: str, scope: Mapping[str, Any]) -> bool:
        approval = approval_store.lookup(approval_id) if approval_store is not None else None
        if not isinstance(approval, Mapping):
            return False
        expiry = approval.get("expires_at")
        try:
            expiry_time = datetime.fromisoformat(str(expiry).replace("Z", "+00:00"))
            created_time = datetime.fromisoformat(str(approval.get("created_at")).replace("Z", "+00:00"))
        except ValueError:
            return False
        expected_resource = {
            "execution_id": scope["execution_id"], "provider": scope["provider"],
            "model": scope["model"], "workflow_id": scope["workflow_id"],
            "workspace_id": scope["workspace_id"], "task_id": scope["task_id"],
            "edit_scope": json.dumps(scope["edit_scope"], separators=(",", ":")),
            "transport": scope.get("transport", "api"),
        }
        if scope.get("transport") == "cli":
            budget = scope.get("budget")
            if not isinstance(budget, Mapping):
                return False
            expected_resource["budget"] = json.dumps(budget, sort_keys=True, separators=(",", ":"))
        if (created_time.tzinfo is None or expiry_time.tzinfo is None
                or not created_time <= datetime.now(timezone.utc) < expiry_time
                or approval.get("approval_ref") != approval_id
                or approval.get("principal") != expected_principal
                or approval.get("approved_by") == expected_principal
                or approval.get("action") != "ai.execute_coding"
                or approval.get("resource") != expected_resource):
            return False
        return True
    return check


def project_protected_roots(payload):
    if payload.get("workspace_id") != "showcase-csv" and payload.get("workflow_id") != "project_native_json":
        return ()
    projects = ROOT / "projects"
    project = projects / payload["workspace_id"]
    candidate = Path(payload["worktree_path"]).resolve(strict=True)
    siblings = tuple(p.resolve() for p in candidate.parent.iterdir() if p.resolve() != candidate)
    return (tuple(p.resolve() for p in projects.iterdir() if p != project) + tuple(
        p.resolve() for p in project.iterdir() if p.name != ".git") + siblings)


def _macos():
    import sys
    return sys.platform == "darwin"


def _keychain_credential():
    """One fixed service/account, with no default backend selection or plaintext fallback."""
    from keyring.backends.macOS import Keyring
    return Keyring().get_password("Automation Rig OpenAI", "openai-api")


class _KeychainCodingAdapter:
    """Delay lookup until the gateway has approved and reserved the specific operation."""

    def __init__(self, payload, scopes, checker, profile, session, config, approval, cancelled):
        from copy import deepcopy
        self.payload = deepcopy(dict(payload))
        self.scopes = deepcopy(dict(scopes))
        self.checker = checker
        self.profile = profile
        self.session = session
        self.config = deepcopy(config)
        self.approval = approval
        self.cancelled = cancelled

    def _check(self, model):
        from engine.dispatch import _ai_coding_permission_scopes
        from engine.machine_policy import check_coding_launch
        request = self.payload
        if (not _macos() or request.get("transport_mode") != "api_only" or request["provider"] != "openai"
                or request["model"] != model or self.profile["inputs_changed"]
                or self.profile["settings"].get("coding_api_credentials") != "macos_keychain"
                or json.loads((ROOT / "config/providers.json").read_text()) != self.config):
            raise ValueError("coding_policy_changed")
        check_coding_launch(ROOT, self.profile, request, self.session)
        # Recompute the exact worktree, endpoint, budget and approval scopes after any OS prompt.
        actual = _ai_coding_permission_scopes(request)
        if (not actual or self.scopes != actual or "process.execute" in actual
                or actual["ai.invoke"]["transport"] != "api"
                or actual["network.external"]["origin"] != "https://api.openai.com"
                or not all(self.checker(name, scope).allowed is True for name, scope in actual.items())
                or not self.approval(request["approval_id"], dict(request, transport="api"))
                or (callable(self.cancelled) and self.cancelled(request["cancellation_token"]))):
            raise ValueError("coding_authority_changed")

    def _request(self, operation, payload, *, model, timeout_seconds, **options):
        import time
        deadline = time.monotonic() + timeout_seconds
        try:
            self._check(model)
            key = _keychain_credential()
            if not (type(key) is str and 1 <= len(key) <= 4096 and key.isascii()
                    and key.isprintable() and not any(c.isspace() for c in key)):
                raise ValueError("missing_credential")
            self._check(model)
            adapter = OpenAIResponsesAdapter(api_key=key)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            call = adapter.count_input_tokens if operation == "count" else adapter.invoke
            return call(payload, model=model, timeout_seconds=remaining, **options)
        except Exception:
            # Backend messages can include account details. The gateway records a generic failure.
            raise RuntimeError("keychain_coding_unavailable") from None

    def count_input_tokens(self, payload, **options):
        return self._request("count", payload, **options)

    def invoke(self, payload, **options):
        return self._request("invoke", payload, **options)


def _build_gateway(payload: Mapping[str, Any], context: Mapping[str, Any], *,
                   config_override: Mapping[str, Any] | None = None) -> AIGateway | GatewayResult | None:
    try:
        config = (dict(config_override) if isinstance(config_override, Mapping)
                  else json.loads((ROOT / "config/providers.json").read_text()))
        provider_name = payload["provider"]
        provider = config["providers"][provider_name]
        if provider_name != "openai" or provider.get("enabled") is not True:
            return None
        if payload["model"] not in provider["models"]:
            return None
        model_spec = provider["models"][payload["model"]]
        if model_spec.get("requires_separate_authorization") is True:
            return None
        scopes = context.get("_trusted_permission_scopes", {})
        checker = context.get("_trusted_permission_check")
        api_authorized = callable(checker) and all(
            isinstance(scopes.get(p), Mapping) and getattr(checker(p, scopes[p]), "allowed", False)
            for p in ("ai.execute_coding", "ai.invoke", "network.external"))
        cli_config = provider.get("transports", {}).get("cli", {})
        executable = cli_config.get("executable", "codex") if isinstance(cli_config, Mapping) else "codex"
        resolved_executable = shutil.which(executable) if isinstance(executable, str) else None
        from engine.machine_policy import AUTH, check_coding_launch, host_reference, resolve
        from engine.budgets import session_budget_context
        session = session_budget_context.get()
        profile = resolve(ROOT)
        check_coding_launch(ROOT,profile,payload,session)
        provider_auth_home = provider_auth_home_ready(host_reference(ROOT,AUTH))
        process_scope_available = isinstance(scopes.get("process.execute"), Mapping)
        network_scope_available = isinstance(scopes.get("network.external"), Mapping)
        cli_authorized = callable(checker) and process_scope_available and network_scope_available
        mode = payload.get("transport_mode", config.get("execution_mode", "cli_only"))
        source = profile["settings"].get("coding_api_credentials") if profile else None
        api_available = False
        if mode == "api_only":
            if source == "macos_keychain":
                api_available = (_macos() and not profile["inputs_changed"]
                                 and payload.get("transport_mode") == "api_only"
                                 and model_spec.get("billing_type", "metered") == "metered")
        selection = select_coding_transport(config, mode=mode,
            provider=provider_name, model=payload["model"],
            api_credentials_available=api_available,
            api_execution_authorized=api_authorized,
            cli_available=bool(resolved_executable),
            cli_authenticated=(context.get("_trusted_cli_authenticated") is True
                               and provider_auth_home is not None),
            cli_execution_authorized=cli_authorized)
        if selection.status != "selected":
            return GatewayResult("denied", reason_code=selection.fallback_reason,
                                 execution_id=payload.get("execution_id"))
        trusted_check = context.get("_trusted_permission_check")
        trusted_scopes = context.get("_trusted_permission_scopes")
        if not callable(trusted_check) or not isinstance(trusted_scopes, Mapping):
            return None

        if selection.transport == "cli":
            if not isinstance(payload.get("worktree_path"), str):
                return GatewayResult("denied", reason_code="cli_candidate_scope_unavailable",
                                     execution_id=payload.get("execution_id"))
            worktree_input = Path(payload["worktree_path"])
            if worktree_input.is_symlink():
                return GatewayResult("denied", reason_code="cli_candidate_scope_invalid",
                                     execution_id=payload.get("execution_id"))
            worktree = worktree_input.resolve(strict=True)
            from engine.candidate_isolation import check_protected_roots
            try:
                check_protected_roots(ROOT, (shared_state_root(ROOT), *project_protected_roots(payload)),
                                      candidate=worktree, authentication_home=provider_auth_home)
            except ValueError as exc:
                reason = str(exc)
                return GatewayResult("denied", reason_code=reason if reason in {
                    "candidate_authentication_scope_invalid", "candidate_isolation_scope_invalid"
                } else "cli_candidate_scope_invalid", execution_id=payload.get("execution_id"))
            if not worktree.is_dir() or worktree.is_relative_to(ROOT.resolve()):
                return GatewayResult("denied", reason_code="cli_candidate_scope_invalid",
                                     execution_id=payload.get("execution_id"))
            if not isinstance(config.get("budget_policy"), Mapping):
                return None
            max_context_bytes = config["budget_policy"].get("max_cli_context_bytes")
            if isinstance(max_context_bytes, bool) or not isinstance(max_context_bytes, int) or max_context_bytes <= 0:
                return GatewayResult("denied", reason_code="cli_context_limit_unavailable",
                                     execution_id=payload.get("execution_id"))
            request_context_limit = payload.get("budget", {}).get("max_local_context_bytes")
            if (isinstance(request_context_limit, bool) or not isinstance(request_context_limit, int)
                    or request_context_limit <= 0):
                return GatewayResult("denied", reason_code="cli_context_limit_unavailable",
                                     execution_id=payload.get("execution_id"))
            effective_context_limit = min(max_context_bytes, request_context_limit)

            def process_policy_factory(argv: list[str], cwd: Path,
                                       writable_outputs: tuple[Path, ...]) -> ProcessPolicy:
                def process_permission(operation: Mapping[str, Any]) -> PermissionDecision:
                    try:
                        check_coding_launch(ROOT,profile,payload,session)
                        exact_process_scope = {
                            "resource": "process", "workspace_id": payload["workspace_id"],
                            "executable": operation["executable"],
                            "invocation": operation["executable"],
                            "cwd": operation["cwd"],
                            "argv": json.dumps(operation["argv"], separators=(",", ":"), ensure_ascii=False),
                        }
                        expected_network_scope = {
                            "resource": "provider_endpoint", "provider": "openai",
                            "transport": "cli",
                            "destinations": json.dumps(
                                [f"{host}:{port}" for host, port in CODEX_PROVIDER_DESTINATIONS],
                                separators=(",", ":"),
                            ),
                        }
                        if trusted_scopes.get("network.external") != expected_network_scope:
                            return PermissionDecision(False, "provider_destination_scope_mismatch")
                        decision = trusted_check("process.execute", exact_process_scope)
                    except Exception:
                        return PermissionDecision(False, "permission_check_failed")
                    if not isinstance(decision, PermissionDecision) or not decision.allowed:
                        return PermissionDecision(False, "permission_denied")
                    try:
                        network_decision = trusted_check(
                            "network.external", trusted_scopes["network.external"])
                    except Exception:
                        return PermissionDecision(False, "network_permission_check_failed")
                    if not isinstance(network_decision, PermissionDecision) or not network_decision.allowed:
                        return PermissionDecision(False, "network_permission_denied")
                    return decision

                if provider_auth_home is None:
                    raise ValueError("cli_dedicated_auth_context_unavailable")
                isolation = MacOSCandidateIsolation(
                    candidate_root=cwd,
                    stable_root=ROOT.resolve(),
                    protected_roots=(shared_state_root(ROOT), *project_protected_roots(payload)),
                    writable_outputs=writable_outputs,
                    authentication_home=provider_auth_home,
                    provider_egress=True,
                )
                return ProcessPolicy(
                    workspace_root=cwd,
                    allowed_cwd_roots=(cwd,),
                    executable_argv_allowlist={argv[0]: [argv[1:]]},
                    allowed_environment_keys=frozenset({"PATH", "HOME", "TMPDIR", "LANG", "CODEX_HOME"}),
                    permission_check=process_permission,
                    candidate_isolation=isolation,
                )

            if session is not None:
                from engine.proposal_retention import private_state_database
                if not private_state_database(shared_state_database(ROOT)):
                    return GatewayResult('denied',reason_code='proposal_retention_database_not_private',execution_id=payload.get('execution_id'))
            def retain_native(attempt_id,output,usage,request):
                from engine.proposal_retention import retain_proposal
                prompt=json.loads(request['input']['prompt'])
                retain_proposal(shared_state_database(ROOT),session_id=session[1],execution_id=payload['execution_id'],
                    attempt_id=attempt_id,candidate=worktree,task_id=payload['task_id'],approval_id=payload['approval_id'],
                    budget=payload['budget'],prompt=prompt,output=output,usage=usage,schema=request['output_schema'])
            adapter = CodexCLIAdapter(
                executable=str(resolved_executable), worktree=worktree,
                cancellation_check=(context.get("_trusted_cancel_check")
                                    if callable(context.get("_trusted_cancel_check")) else None),
                process_policy_factory=process_policy_factory,
                max_context_bytes=effective_context_limit,
                proposal_retainer=retain_native if session is not None else None,
            )
            billing_type = "subscription"
        else:
            billing_type = "metered"
        approval_path = shared_state_root(ROOT) / "state/approvals.db"
        approval_store = ApprovalStore(approval_path, read_only=True) if approval_path.is_file() else None
        approval = _approval_check(approval_store, "development")
        if selection.transport == "api":
            if source == "macos_keychain":
                adapter = _KeychainCodingAdapter(payload, trusted_scopes, trusted_check, profile, session,
                                                  config, approval, context.get("_trusted_cancel_check"))
            else:
                return None
        usage_ledger = UsageLedger(shared_state_database(ROOT))
        budget_store = DurableBudgetStore(shared_state_database(ROOT), uuid.uuid4().hex)
        def permission_check(permission: str, _scope: Mapping[str, Any]) -> bool:
            exact = trusted_scopes.get(permission)
            if not isinstance(exact, Mapping):
                return False
            decision = trusted_check(permission, exact)
            return bool(getattr(decision, "allowed", False))

        output_schema = json.loads(_OUTPUT_SCHEMA_PATH.read_text())
        capabilities = {provider_name: {"enabled": True, "models": {payload["model"]: {
            "max_timeout_seconds": config["budget_policy"]["max_task_duration_seconds"],
            "max_input_tokens": model_spec["max_input_tokens"],
            "max_output_tokens": model_spec["max_output_tokens"],
            "billing_type": billing_type, "input_schema": _INPUT_SCHEMA,
            "output_schema": PROPOSAL_SCHEMA
        }}}}
        if selection.transport == "cli":
            capabilities[provider_name]["models"][payload["model"]]["max_context_bytes"] = max_context_bytes
        gateway = AIGateway(capabilities=capabilities, adapters={provider_name: adapter},
                         permission_check=permission_check,
                         approval_check=approval,
                         # This host builder has already bound the independent development
                         # approval principal. Do not take agent attribution from payload.
                         usage_recorder=lambda event: usage_ledger({**event, "agent_id": "idris"}),
                         durable_budget_store=budget_store)
        gateway.transport_selection = selection
        return gateway
    except (KeyError, OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


def run(payload: Mapping[str, Any], context: Mapping[str, Any]) -> dict[str, Any]:
    task_id = payload.get("task_id") if isinstance(payload, Mapping) else None
    execution_id = payload.get("execution_id") if isinstance(payload, Mapping) else None
    base = {"status": "blocked", "task_id": task_id or "unknown", "execution_id": execution_id or "unknown",
            "provider": payload.get("provider") if isinstance(payload, Mapping) else None,
            "model": payload.get("model") if isinstance(payload, Mapping) else None,
            "changed_files": [], "usage": None, "ai_invocations": 0, "error_code": "coding_task_unavailable"}
    from engine.platform_support import native_effects_supported
    if not native_effects_supported():
        return {**base, "error_code": "platform_native_effects_unavailable"}
    if not isinstance(payload, Mapping):
        return {**base, "error_code": "invalid_request"}
    try:
        if payload.get("workspace_id") != "rig-build":
            from engine.project_pilot_authority import coding_authorised
            if not coding_authorised(payload):
                return {**base, "error_code": "project_goal_authority_required"}
        worktree_input = Path(payload["worktree_path"])
        repository_input = Path(payload["repository_path"])
        if worktree_input.is_symlink() or repository_input.is_symlink():
            return {**base, "error_code": "worktree_scope_invalid"}
        worktree = worktree_input.resolve(strict=True)
        repository = repository_input.resolve(strict=True)
        if not worktree.is_dir() or not repository.is_dir() or worktree == repository:
            return {**base, "error_code": "worktree_scope_invalid"}
        allowed = {relative: _path_in_worktree(worktree, relative) for relative in payload["edit_scope"]}
        if any(path is None for path in allowed.values()):
            return {**base, "error_code": "edit_scope_invalid"}
        scope_map = context.get("_trusted_permission_scopes", {})
        checker = context.get("_trusted_permission_check")
        if not callable(checker) or not isinstance(scope_map, Mapping):
            return {**base, "error_code": "trusted_permission_context_missing"}
        deterministic = payload.get("deterministic_edit")
        from engine.external_change import is_external, native_external_authority, ZERO_BUDGET, MAX_CHANGE_BYTES, MAX_FILE_BYTES
        external = is_external(deterministic)
        if external and not native_external_authority(task_id,deterministic):
            return {**base,"error_code":"external_native_authority_required"}
        required = (["filesystem.read", "filesystem.write", "filesystem.create"] if deterministic is not None else
                    ["ai.execute_coding", "ai.invoke", "network.external", "filesystem.read",
                     "filesystem.write", "filesystem.create", "telemetry.publish", "approval.read"])
        for permission in required:
            scope = scope_map.get(permission)
            if not isinstance(scope, Mapping) or not getattr(checker(permission, scope), "allowed", False):
                return {**base, "error_code": "permission_denied"}
        # Prepare only exact authorised parent paths, after permission checks.
        # Descriptor-relative creation refuses symlinks and non-directories.
        if deterministic is None or external:
            for relative in allowed:
                with _edit_parent(worktree, relative, create=True):
                    pass
        originals = {relative: _edit_state(worktree, relative) for relative in allowed}
        native_entries=None
        if external:
            from engine.publish_preflight import SECRET
            import ast
            changes=deterministic.get("changes")
            if (payload.get("provider")!="external" or payload.get("model")!="git"
                    or payload.get("budget")!=ZERO_BUDGET or not isinstance(changes,list)
                    or not changes or any(not isinstance(c,Mapping) or set(c)!={"path","previous_sha256","content"}
                                          or not isinstance(c["content"],str) for c in changes)
                    or len(changes)!=len(allowed) or {c["path"] for c in changes}!=set(allowed)):
                return {**base,"error_code":"external_change_invalid"}
            total=0
            for change in changes:
                data=change["content"].encode("utf-8");total+=len(data)
                if len(data)>MAX_FILE_BYTES or total>MAX_CHANGE_BYTES or b"\x00" in data or SECRET.search(data):
                    return {**base,"error_code":"external_change_content_invalid"}
                if change["path"].endswith(".py"):
                    try:ast.parse(change["content"])
                    except SyntaxError:return {**base,"error_code":"external_change_content_invalid"}
            base["provider"] = base["model"] = None
        elif deterministic is not None:
            # Only an explicit, unique, existing-file replacement is deterministic.
            # Failure never silently falls through to the provider.
            if not isinstance(deterministic, Mapping) or len(allowed) != 1:
                return {**base, "error_code": "deterministic_edit_invalid"}
            relative = next(iter(allowed))
            before = deterministic.get("before")
            after = deterministic.get("after")
            if (not isinstance(before, str) or not before or not isinstance(after, str)
                    or before == after or originals[relative][2] != deterministic.get("previous_sha256")):
                return {**base, "error_code": "deterministic_edit_invalid"}
            # Pin the parent, open without following symlinks, and verify the
            # exact bytes against the original state before deriving the change.
            with _edit_parent(worktree, relative) as (parent, name, identities):
                if identities != originals[relative][0]:
                    return {**base, "error_code": "source_changed_during_invocation"}
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                with os.fdopen(fd, "rb") as stream:
                    info = os.fstat(stream.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_size > 131072:
                        return {**base, "error_code": "deterministic_edit_invalid"}
                    data = stream.read(131073)
            if hashlib.sha256(data).hexdigest() != originals[relative][2] or len(data) > 131072:
                return {**base, "error_code": "source_changed_during_invocation"}
            text = data.decode("utf-8")
            if text.count(before) != 1:
                return {**base, "error_code": "deterministic_match_not_unique"}
            replacement = text.replace(before, after, 1)
            if len(replacement.encode("utf-8")) > 131072:
                return {**base, "error_code": "deterministic_edit_invalid"}
            changes = [{"path": relative, "previous_sha256": originals[relative][2], "content": replacement}]
            base["provider"] = base["model"] = None
        else:
            gateway = _build_gateway(payload, context)
            if isinstance(gateway, GatewayResult):
                return {**base, "error_code": gateway.reason_code or "transport_unavailable"}
            if gateway is None:
                return {**base, "error_code": "provider_unavailable_or_inactive"}
            # Native providers propose anchored operations, not filesystem edits.
            # Supply the trusted pre-invocation hashes so the read-only model does
            # not need a shell command to compute them (null means a new file).
            try:
                prompt = proposal_prompt(payload["task_prompt"], [
                    {"path": relative, "previous_sha256": originals[relative][2],
                     "exists": originals[relative][1] is not None} for relative in sorted(allowed)])
            except (ValueError, TypeError, KeyError):
                return {**base, "error_code": "coding_context_edit_state_changed"}
            request = {
                "execution_id": payload["execution_id"], "provider": payload["provider"], "model": payload["model"],
                "transport": getattr(getattr(gateway, "transport_selection", None), "transport", "api"),
                "fallback_reason": getattr(getattr(gateway, "transport_selection", None), "fallback_reason", None),
                "workflow_id": payload["workflow_id"], "workspace_id": payload["workspace_id"],
                "task_id": payload["task_id"], "reason": payload["reason"], "approval_id": payload["approval_id"],
                "cancellation_token": payload["cancellation_token"], "edit_scope": payload["edit_scope"],
                "context_refs": [{"ref": f"backlog:{task_id}", "resource_scope": f"task:{task_id}"}],
                "input": {"prompt": prompt}, "budget": payload["budget"],
            }
            result = gateway.invoke(request)
            base["usage"] = _public_usage(result.usage)
            base["ai_invocations"] = result.invocation_count
            if result.status != "succeeded" or not isinstance(result.output, Mapping):
                return {**base, "status": "failed" if result.status == "failed" else "blocked",
                        "usage": _public_usage(result.usage), "error_code": result.reason_code or "provider_failed"}
            changes = result.output.get("changes")
            data=json.loads(prompt)
            if data.get('proposal_contract_version')==2:
                native_entries={entry['path']:entry for entry in data['source_context']['files']}
        if not isinstance(changes, list) or any(not isinstance(item, Mapping) for item in changes):
            return {**base, "status": "failed", "usage": base["usage"],
                    "error_code": "provider_changes_invalid"}
        staged = []
        seen = set()
        for change in changes:
            relative = change.get("path")
            target = allowed.get(relative) if isinstance(relative, str) else None
            if target is None or relative in seen:
                return {**base, "status": "failed", "usage": base["usage"],
                        "error_code": "provider_edit_scope_violation"}
            seen.add(relative)
            original = originals[relative]
            if (change.get("previous_sha256") != original[2]
                    or not _edit_unchanged(worktree, relative, original)):
                return {**base, "status": "blocked", "error_code": "source_changed_during_invocation"}
            if native_entries is not None:
                try:encoded=_reconstruct_edit(worktree,relative,original,change,native_entries[relative])
                except ValueError as exc:return {**base,"status":"failed","error_code":str(exc)}
            else:
                content = change.get("content")
                if not isinstance(content, str):
                    return {**base, "status": "failed", "usage": base["usage"],
                            "error_code": "provider_change_content_invalid"}
                encoded = content.encode("utf-8")
            # Identical bytes do not constitute an implementation effect.
            if original[2] == hashlib.sha256(encoded).hexdigest():
                continue
            staged.append((relative, encoded, original[3]))
        if not staged:
            return {**base, "status": "failed", "error_code": "implementation_no_changes"}
        temporary = []
        changed = base["changed_files"]
        with ExitStack() as parents:
            try:
                for relative, content, mode in staged:
                    parent, name, identities = parents.enter_context(_edit_parent(worktree, relative))
                    if identities != originals[relative][0]:
                        return {**base, "error_code": "source_changed_during_invocation"}
                    temp = ".rig-candidate-" + uuid.uuid4().hex
                    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                 0o600, dir_fd=parent)
                    temporary.append((parent, temp, name, relative, content))
                    with os.fdopen(fd, "wb") as stream:
                        stream.write(content)
                        stream.flush()
                        os.fchmod(stream.fileno(), mode)
                        os.fsync(stream.fileno())
                # Validate every target before publishing any member of the set.
                if any(not _edit_unchanged(worktree, relative, originals[relative])
                       for _parent, _temp, _name, relative, _content in temporary):
                    return {**base, "error_code": "source_changed_during_invocation"}
                for parent, temp, name, relative, content in temporary:
                    if any(not getattr(checker(permission, scope_map[permission]), "allowed", False)
                           for permission in required):
                        return {**base, "error_code": "permission_denied"}
                    if not _edit_unchanged(worktree, relative, originals[relative]):
                        return {**base, "error_code": "source_changed_during_invocation"}
                    os.replace(temp, name, src_dir_fd=parent, dst_dir_fd=parent)
                    changed.append({"path": relative, "sha256": hashlib.sha256(content).hexdigest()})
                    os.fsync(parent)
            finally:
                for parent, temp, _name, _relative, _content in temporary:
                    try:
                        os.unlink(temp, dir_fd=parent)
                    except FileNotFoundError:
                        pass
        return {"status": "succeeded", "task_id": task_id, "execution_id": execution_id,
                "provider": base["provider"], "model": base["model"], "changed_files": changed,
                "usage": base["usage"], "ai_invocations": base["ai_invocations"], "error_code": None}
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        return {**base, "status": "failed", "error_code": "coding_task_failed"}


def _public_usage(value: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    return {key: value.get(source) for key, source in {
        "input_tokens": "input_tokens", "cached_tokens": "cached_tokens", "output_tokens": "output_tokens",
        "reasoning_tokens": "reasoning_tokens", "duration_ms": "duration_ms",
        "cost_amount": "cost_amount", "cost_currency": "cost_currency"}.items()}

"""Validated read-only access to the runtime grant inventories."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
import json
import stat
from threading import RLock
from pathlib import Path
from typing import Any

from engine.runtime_paths import runtime_grant_path

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parents[1]
GRANT_SCHEMA = "https://automation-rig.local/contracts/permission-grant.v1.schema.json"
STORE_SCHEMA = "https://automation-rig.local/contracts/runtime-grant-store.v1.schema.json"


@dataclass(frozen=True)
class GrantStore:
    """Immutable validated grant inventory; intentionally exposes no write API."""

    authorization: Mapping[str, Any]
    grants: tuple[Mapping[str, Any], ...]
    runtime_inventory: Path | None = None

    def grant_sets_for(
        self,
        *,
        principal: str,
        workflow: str,
        workspace: str,
        permission: str,
        scope: Mapping[str, str],
    ) -> dict[str, list[dict[str, Any]]]:
        """Provide only exact selector/scope matches to the existing evaluator."""
        match = [
            deepcopy(dict(grant))
            for grant in self.grants
            if grant.get("principal") == principal
            and grant.get("workflow") == workflow
            and grant.get("workspace") == workspace
            and grant.get("permission") == permission
            and grant.get("scope") == dict(scope)
            and (self.runtime_inventory is None or not _allow_is_revoked(grant, self.runtime_inventory))
        ]
        # The evaluator independently requires an allow at all three policy
        # layers. The same human-authorised, fully scoped record is supplied
        # as evidence to each layer; no selector is broadened or inferred.
        return {layer: deepcopy(match) for layer in ("agent", "workflow", "workspace")}


class GrantStoreError(ValueError):
    """Safe machine-readable grant-store failure."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def load_grant_store(repo_root: str | Path = ROOT, *, inventory_path: Path | None = None) -> GrantStore:
    """Validate an inventory. The legacy path is for explicit diagnostics/migration only.

    Runtime callers use LazyGrantStore, which never falls back to repository grants.
    """
    root = Path(repo_root).resolve()
    try:
        contracts = root / "contracts"
        store_schema = json.loads((contracts / "runtime-grant-store.v1.schema.json").read_text())
        grant_schema = json.loads((contracts / "permission-grant.v1.schema.json").read_text())
        vocabulary = json.loads((root / "rig-build/architecture/permission-vocabulary.json").read_text())
        store = json.loads((inventory_path if inventory_path is not None else root / "rig-build/permissions/runtime-grants.json").read_text())
        Draft202012Validator.check_schema(store_schema)
        Draft202012Validator.check_schema(grant_schema)
    except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError):
        raise GrantStoreError("grant_store_unavailable") from None

    format_checker = FormatChecker()
    local_registry = Registry().with_resource(
        GRANT_SCHEMA, Resource.from_contents(grant_schema)
    )
    if not Draft202012Validator(
        store_schema, registry=local_registry, format_checker=format_checker
    ).is_valid(store):
        raise GrantStoreError("grant_store_invalid")
    permissions = vocabulary.get("permissions") if isinstance(vocabulary, Mapping) else None
    if not isinstance(permissions, list) or not all(isinstance(item, str) for item in permissions):
        raise GrantStoreError("permission_vocabulary_invalid")
    if grant_schema.get("properties", {}).get("permission", {}).get("enum") != permissions:
        raise GrantStoreError("permission_vocabulary_mismatch")

    validator = Draft202012Validator(grant_schema, format_checker=format_checker)
    identifiers: set[str] = set()
    grants: list[Mapping[str, Any]] = []
    envelope_receipts = {}
    for grant in store["grants"]:
        if not validator.is_valid(grant):
            raise GrantStoreError("grant_invalid")
        if grant["permission"] not in permissions or grant["grant_id"] in identifiers:
            raise GrantStoreError("grant_inventory_invalid")
        identifiers.add(grant["grant_id"])
        if 'envelope_approval' in grant:
            _verify_envelope_grant(grant, root, inventory_path, envelope_receipts)
        grants.append(deepcopy(grant))
    runtime_inventory = Path(inventory_path) if inventory_path is not None and Path(inventory_path) == runtime_grant_path(root) else None
    return GrantStore(deepcopy(store["authorization"]), tuple(grants), runtime_inventory)


def _revocation_marker(path, digest):
    return path.parent / "history" / ("revoked-" + digest + ".json")


def _is_revoked(path, digest):
    # The presence of even an incomplete write-ahead marker denies authority.
    # An unreadable history must never be interpreted as an absent revocation.
    journal = path.parent / "history"
    if journal.is_symlink():
        raise GrantStoreError("runtime_inventory_boundary_invalid")
    try:
        _revocation_marker(path, digest).lstat()
        return True
    except FileNotFoundError:
        return False


def _allow_is_revoked(grant, path):
    import re
    match = re.fullmatch(r"envelope-([0-9a-f]{64})-[0-9]+", grant["grant_id"])
    return grant["effect"] == "allow" and match is not None and _is_revoked(path, match.group(1))


class LazyGrantStore:
    """Cache validated records, never an allow/deny decision.

    Only the trusted operator may replace the inventory (atomic replacement).
    Check its identity on every request, including effect-time rechecks. A missing,
    unreadable or changing inventory never falls back to the previous snapshot.
    The trusted runtime's schemas are fixed for the lifetime of its execution.
    """

    def __init__(self, repo_root: str | Path = ROOT):
        self._root = Path(repo_root)
        self._identity = None
        self._store = None
        self._lock = RLock()
        self.reload_count = 0

    @staticmethod
    def _file_identity(path: Path) -> tuple:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or not info.st_mode & 0o400:
            raise GrantStoreError("grant_store_unavailable")
        return (path, info.st_dev, info.st_ino, info.st_mode, info.st_uid,
                info.st_gid, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    def grant_sets_for(self, **selectors: Any) -> dict[str, list[dict[str, Any]]]:
        with self._lock:
            try:
                path = runtime_grant_path(self._root)
                identity = self._file_identity(path)
                if identity != self._identity or self._store is None:
                    self._identity = self._store = None
                    store = load_grant_store(self._root, inventory_path=path)
                    if (runtime_grant_path(self._root) != path
                            or self._file_identity(path) != identity):
                        raise GrantStoreError("grant_store_changed_during_read")
                    self._store, self._identity = store, identity
                    self.reload_count += 1
                return self._store.grant_sets_for(**selectors)
            except (OSError, ValueError) as exc:
                self._identity = self._store = None
                if isinstance(exc, GrantStoreError):
                    raise
                raise GrantStoreError("grant_store_unavailable") from None


def envelope_fingerprint(envelope: Mapping[str, Any]) -> str:
    """Identity of exact operator-reviewed limits, resources and capabilities."""
    import hashlib
    return hashlib.sha256(json.dumps(envelope, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _envelope_grant(envelope, capability, index, digest, approval_ref, path):
    grant = {**{k:v for k,v in capability.items() if k!='activation'},
             'grant_id':f'envelope-{digest}-{index}', 'workspace':envelope['workspace_id'],
             'provenance':f'operator envelope {digest}', 'validity':{'expires_at':envelope['expires_at']}}
    if envelope.get('approval_mode')=='envelope':
        grant['approval_ref']=approval_ref
        grant['envelope_approval']={'resource':'runtime_grants','session_id':envelope['session_id'],'path':str(path)}
    return grant


def _verify_envelope_grant(grant, root, inventory_path, cache):
    """Only a capability in the exact operator-approved envelope can inherit its approval."""
    import re
    try:
        path=runtime_grant_path(root)
        if inventory_path is None or Path(inventory_path)!=path:
            raise ValueError('not_runtime_inventory')
        match=re.fullmatch(r'envelope-([0-9a-f]{64})-([0-9]+)',grant['grant_id'])
        if match is None:raise ValueError('invalid_envelope_grant_id')
        digest,index=match.group(1),int(match.group(2))
        if digest not in cache:
            receipt=path.parent/'history'/f'{digest}.json'
            if receipt.resolve(strict=True)!=receipt or not receipt.is_file():raise ValueError('invalid_envelope_receipt')
            record=json.loads(receipt.read_text());env=record['envelope']
            schema=json.loads((root/'contracts/operating-envelope.v1.schema.json').read_text())
            if (env.get('approval_mode')!='envelope' or envelope_fingerprint(env)!=digest
                    or not Draft202012Validator(schema,format_checker=FormatChecker()).is_valid(env)):
                raise ValueError('invalid_envelope_receipt')
            cache[digest]=record
        record=cache[digest];env=record['envelope']
        cap=env['capabilities'][index]
        if cap.get('activation','session')!=env.get('authority_role','session'):
            raise ValueError('inactive_envelope_grant')
        if grant!=_envelope_grant(env,cap,index,digest,record['approval_ref'],path):
            raise ValueError('envelope_grant_scope_mismatch')
    except (OSError,ValueError,TypeError,KeyError,IndexError):
        raise GrantStoreError('envelope_grant_provenance_invalid') from None


def provision_operating_envelope(envelope, *, approval_ref, approval_store, repo_root=ROOT):
    """Operator bootstrap only: install exact independently approved finite grants.

    No dispatcher binding exposes this writer to an agent. The trusted operator
    supplies the ApprovalStore, and all effect-time readers remain LazyGrantStore.
    Each capability retains its own exact action/resource approval; the envelope
    authorisation cannot substitute for independent quality or merge decisions.
    """
    from engine.platform_support import native_effects_supported
    if not native_effects_supported():
        raise GrantStoreError("platform_native_effects_unavailable")
    from datetime import datetime, timezone
    import hashlib
    import os
    from engine.backlog import _atomic_write, _backlog_lock
    from engine.permissions import _check_approval
    from engine.evidence import source_fingerprint
    root = Path(repo_root).resolve()
    try:
        if root != ROOT.resolve():
            raise GrantStoreError('trusted_runtime_required')
        schema = json.loads((root / 'contracts/operating-envelope.v1.schema.json').read_text())
        if not Draft202012Validator(schema, format_checker=FormatChecker()).is_valid(envelope):
            raise GrantStoreError('operating_envelope_invalid')
        from engine.machine_policy import verify_binding
        try:
            verify_binding(root,envelope)
        except (ValueError, OSError, RuntimeError, KeyError, TypeError):
            raise GrantStoreError('machine_policy_changed') from None
        now = datetime.now(timezone.utc)
        expiry = datetime.fromisoformat(envelope['expires_at'].replace('Z', '+00:00'))
        if expiry <= now:
            raise GrantStoreError('operating_envelope_expired')
        if 'controller_commit' in envelope:
            from engine.git_source_identity import verify_checkout
            if not verify_checkout(root, envelope['controller_commit']):
                raise GrantStoreError('operating_envelope_controller_commit_changed')
        elif source_fingerprint(root)['digest'] != envelope['source_fingerprint']:
            raise GrantStoreError('operating_envelope_source_changed')
        workspace = Path(envelope['workspace_root'])
        worktrees = Path(envelope['worktree_root'])
        if (not workspace.is_absolute() or not worktrees.is_absolute()
                or workspace.resolve() != workspace or worktrees.resolve() != worktrees
                or workspace == worktrees or workspace == Path('/') or worktrees == Path('/')
                or not worktrees.is_relative_to(workspace)
                or worktrees.is_relative_to(root) or root.is_relative_to(worktrees)):
            raise GrantStoreError('operating_envelope_boundary_invalid')
        path = runtime_grant_path(root)
        if path.is_relative_to(root) or path.is_symlink():
            raise GrantStoreError('runtime_inventory_boundary_invalid')
        current = Path(path.anchor)
        for part in path.parts[1:-1]:
            current = current / part
            if current.is_symlink():
                raise GrantStoreError('runtime_inventory_boundary_invalid')
        digest = envelope_fingerprint(envelope)
        resource = {'resource':'runtime_grants','session_id':envelope['session_id'],'path':str(path)}
        def approved(ref, principal, action, scope):
            error = _check_approval(approval_store, ref, principal=principal, action=action,
                                    resource=scope, fingerprint=digest, now=datetime.now(timezone.utc))
            if error:raise GrantStoreError(error)
            record = approval_store.lookup(ref)
            if (record.get('approval_kind') != 'permission_grant'
                    or record.get('source_fingerprint') != envelope['source_fingerprint']
                    or record.get('target_fingerprint') != envelope['target_fingerprint']
                    or datetime.fromisoformat(record['expires_at'].replace('Z','+00:00')) < expiry):
                raise GrantStoreError('operating_envelope_approval_mismatch')
        approved(approval_ref, 'operator_runtime', 'filesystem.write', resource)
        grant_schema = json.loads((root / 'contracts/permission-grant.v1.schema.json').read_text())
        validator = Draft202012Validator(grant_schema, format_checker=FormatChecker())
        grants = []
        for index, capability in enumerate(envelope['capabilities']):
            scope=capability['scope']
            if (scope.get('task_id') is not None and scope['task_id'] not in envelope['task_allowlist']
                    or any(scope.get(k)=='/' for k in ['path','source_root','repository_path','cwd'])):
                raise GrantStoreError('operating_envelope_scope_invalid')
            if scope.get('resource')=='registered_task_operation' and (
                    scope.get('controller_source')!=envelope['source_fingerprint']
                    or scope.get('lineage_origin')!=envelope['target_fingerprint']
                    or scope.get('workspace_root')!=str(workspace) or scope.get('worktree_root')!=str(worktrees)
                    or scope.get('permission')!=capability['permission']):
                raise GrantStoreError('operating_envelope_scope_invalid')
            if envelope.get('approval_mode')!='envelope':
                approved(capability['approval_ref'], capability['principal'], capability['permission'], capability['scope'])
            if capability.get('activation','session')!=envelope.get('authority_role','session'):
                continue
            grant = _envelope_grant(envelope,capability,index,digest,approval_ref,path)
            if not validator.is_valid(grant):raise GrantStoreError('operating_envelope_grant_invalid')
            grants.append(grant)
        path.parent.mkdir(parents=True, exist_ok=True)
        with _backlog_lock(path.parent / 'provisioning.lock'):
            # Recheck approvals under the writer lock. Readers re-evaluate them at use.
            approved(approval_ref, 'operator_runtime', 'filesystem.write', resource)
            if _is_revoked(path, digest):
                raise GrantStoreError('operating_envelope_revoked')
            journal = path.parent / 'history'; journal.mkdir(exist_ok=True)
            if journal.is_symlink():
                raise GrantStoreError('runtime_inventory_boundary_invalid')
            receipt = journal / f'{digest}.json'
            if receipt.is_symlink():
                raise GrantStoreError('operating_envelope_receipt_conflict')
            if receipt.exists():
                prior = json.loads(receipt.read_text())
                if prior.get('envelope') != envelope or prior.get('approval_ref') != approval_ref:
                    raise GrantStoreError('operating_envelope_receipt_conflict')
            if path.exists():
                existing = load_grant_store(root, inventory_path=path)
                raw = json.loads(path.read_text())
                by_id = {g['grant_id']:g for g in existing.grants}
                for grant in grants:
                    if grant['grant_id'] in by_id and by_id[grant['grant_id']] != grant:
                        raise GrantStoreError('operating_envelope_grant_conflict')
                raw['grants'].extend(g for g in grants if g['grant_id'] not in by_id)
            else:
                raw = {'version':'1.0.0','authorization':{'authorizing_party':'human_operator',
                    'authorized_on':now.date().isoformat(),'authorization_record':approval_ref,
                    'purpose':'Exact approved bounded operating envelope',
                    'exclusions':['unlisted operations','self authorisation','paid API fallback','stable promotion']},'grants':grants}
            data = (json.dumps(raw, indent=2)+'\n').encode()
            # Immutable write-ahead receipt survives interruption before inventory replacement.
            audit = {'envelope':envelope,'approval_ref':approval_ref,'inventory_sha256':hashlib.sha256(data).hexdigest()}
            audit_bytes = (json.dumps(audit, sort_keys=True, indent=2)+'\n').encode()
            if not receipt.exists():
                fd=os.open(receipt, os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd,'wb') as stream:
                    stream.write(audit_bytes); stream.flush(); os.fsync(stream.fileno())
                directory = os.open(journal, os.O_RDONLY)
                try: os.fsync(directory)
                finally: os.close(directory)
            _atomic_write(path, data)
            os.chmod(path, 0o600)
        return {'status':'provisioned','envelope_fingerprint':digest,'grant_ids':[g['grant_id'] for g in grants], 'receipt':str(receipt)}
    except GrantStoreError:
        raise
    except (OSError, ValueError, TypeError, KeyError):
        raise GrantStoreError('operating_envelope_provisioning_failed') from None


def release_operating_envelope(envelope_digest: str, grant_ids: list[str], *, repo_root=ROOT):
    """Remove only this approved envelope's grants; retain immutable provenance.

    Narrowing authority is permitted even after expiry. This operator-host API
    is intentionally absent from the agent dispatcher and never creates grants.
    """
    from engine.platform_support import native_effects_supported
    if not native_effects_supported():
        raise GrantStoreError("platform_native_effects_unavailable")
    import hashlib
    import re
    from engine.backlog import _backlog_lock, _atomic_write
    if not isinstance(envelope_digest,str) or not re.fullmatch('[a-f0-9]{64}',envelope_digest):
        raise GrantStoreError('release_identity_invalid')
    if not isinstance(grant_ids,list) or any(not isinstance(g,str) or not g.startswith('envelope-'+envelope_digest+'-') for g in grant_ids):
        raise GrantStoreError('release_identity_invalid')
    root=Path(repo_root).resolve()
    if root!=ROOT.resolve():raise GrantStoreError('trusted_runtime_required')
    path=runtime_grant_path(root)
    if path.is_symlink():raise GrantStoreError('runtime_inventory_boundary_invalid')
    current=Path(path.anchor)
    for part in path.parts[1:-1]:
        current=current/part
        if current.is_symlink():raise GrantStoreError('runtime_inventory_boundary_invalid')
    with _backlog_lock(path.parent/'provisioning.lock'):
        current=load_grant_store(repo_root,inventory_path=path)
        for grant in current.grants:
            if grant['grant_id'] in grant_ids and grant['provenance']!='operator envelope '+envelope_digest:
                raise GrantStoreError('release_provenance_conflict')
        raw=json.loads(path.read_text())
        raw['grants']=[g for g in raw['grants'] if g['grant_id'] not in grant_ids]
        receipt=path.parent/'history'/('released-'+envelope_digest+'.json')
        audit=(json.dumps({'envelope_fingerprint':envelope_digest,'released_grant_ids':sorted(grant_ids)},sort_keys=True,indent=2)+'\n').encode()
        if receipt.exists():
            if receipt.read_bytes()!=audit:raise GrantStoreError('release_receipt_conflict')
        else:
            from tools.release.build_manifest import _write_immutable
            if _write_immutable(receipt,audit)!='manifest_prepared':raise GrantStoreError('release_receipt_failed')
        _atomic_write(path,(json.dumps(raw,indent=2)+'\n').encode())
    return {'status':'released','grant_ids':grant_ids}

def revoke_operating_envelope(envelope_digest: str, *, approval_ref: str, approval_store, repo_root=ROOT):
    """Permanently withdraw exact envelope allows; retain denies until expiry.

    Unlike temporary release, the immutable write-ahead marker prevents
    provisioning the old envelope again, even from a restored inventory.
    The trusted operator must approve this separate exact action.
    """
    from engine.platform_support import native_effects_supported
    if not native_effects_supported():
        raise GrantStoreError("platform_native_effects_unavailable")
    import os
    import re
    from datetime import datetime, timezone
    from engine.backlog import _backlog_lock, _atomic_write
    from engine.permissions import _check_approval
    from tools.release.build_manifest import _write_immutable
    root = Path(repo_root).resolve()
    if root != ROOT.resolve():
        raise GrantStoreError("trusted_runtime_required")
    if not isinstance(envelope_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", envelope_digest):
        raise GrantStoreError("revocation_identity_invalid")
    path = runtime_grant_path(root)
    try:
        if path.is_relative_to(root) or path != path.resolve():
            raise GrantStoreError("runtime_inventory_boundary_invalid")
        with _backlog_lock(path.parent / "provisioning.lock"):
            journal = path.parent / "history"
            receipt = journal / (envelope_digest + ".json")
            if receipt != receipt.resolve(strict=True) or not receipt.is_file():
                raise GrantStoreError("revocation_provenance_invalid")
            original = json.loads(receipt.read_text())
            envelope = original["envelope"]
            schema = json.loads((root / "contracts/operating-envelope.v1.schema.json").read_text())
            if (envelope_fingerprint(envelope) != envelope_digest
                    or not Draft202012Validator(schema, format_checker=FormatChecker()).is_valid(envelope)):
                raise GrantStoreError("revocation_provenance_invalid")
            scope = {"resource": "runtime_grant_revocation", "envelope_digest": envelope_digest, "path": str(path)}
            error = _check_approval(approval_store, approval_ref, principal="operator_runtime",
                action="filesystem.write", resource=scope, fingerprint=envelope_digest, now=datetime.now(timezone.utc))
            if error:
                raise GrantStoreError(error)
            approval = approval_store.lookup(approval_ref)
            if (approval.get("approval_kind") != "permission_grant"
                    or approval.get("source_fingerprint") != envelope["source_fingerprint"]
                    or approval.get("target_fingerprint") != envelope["target_fingerprint"]):
                raise GrantStoreError("revocation_approval_mismatch")
            expected = {_envelope_grant(envelope, cap, index, envelope_digest, original["approval_ref"], path)["grant_id"]:
                        _envelope_grant(envelope, cap, index, envelope_digest, original["approval_ref"], path)
                        for index, cap in enumerate(envelope["capabilities"])
                        if cap.get("activation", "session") == envelope.get("authority_role", "session")}
            revoked = sorted(gid for gid, grant in expected.items() if grant["effect"] == "allow")
            retained = sorted(gid for gid, grant in expected.items() if grant["effect"] == "deny")
            if path.exists():
                existing = load_grant_store(root, inventory_path=path)
                for grant in existing.grants:
                    if grant["grant_id"].startswith("envelope-" + envelope_digest + "-") and expected.get(grant["grant_id"]) != grant:
                        raise GrantStoreError("revocation_provenance_invalid")
                raw = json.loads(path.read_text())
            else:
                raw = None
            marker = _revocation_marker(path, envelope_digest)
            audit = {"envelope_fingerprint": envelope_digest, "approval_ref": approval_ref,
                     "revoked_grant_ids": revoked, "retained_deny_grant_ids": retained}
            result = _write_immutable(marker, (json.dumps(audit, sort_keys=True, indent=2) + "\n").encode())
            if result not in {"manifest_prepared", "manifest_already_prepared"}:
                raise GrantStoreError("revocation_receipt_conflict")
            directory = os.open(journal, os.O_RDONLY)
            try: os.fsync(directory)
            finally: os.close(directory)
            if raw is not None:
                raw["grants"] = [g for g in raw["grants"] if g["grant_id"] not in revoked]
                _atomic_write(path, (json.dumps(raw, indent=2) + "\n").encode())
            return {"status": "revoked", **audit}
    except GrantStoreError:
        raise
    except (OSError, ValueError, TypeError, KeyError):
        raise GrantStoreError("operating_envelope_revocation_failed") from None

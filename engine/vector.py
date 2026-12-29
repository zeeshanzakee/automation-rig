"""Lazy Chroma adapter with structured, read-only health evidence."""

from __future__ import annotations

from dataclasses import dataclass
import errno
import hashlib
import importlib
import json
from importlib import metadata
import ipaddress
import math
from pathlib import Path
import re
from typing import Any

from engine.foundation import ROOT, read


_CONFIG_PATH = Path("knowledge/vector/config.json")
_EMBEDDING_CONFIG_PATH = Path("knowledge/vector/embedding_config.json")
_SCOPE = re.compile(r"[a-z][a-z0-9-]{0,62}")


@dataclass(frozen=True)
class VectorAccessContext:
    """Identity and sharing scopes supplied by the trusted permission gateway."""

    project_id: str
    shared_scopes: tuple[str, ...] = ()


class EmbeddingUnavailable(RuntimeError):
    pass


class EmbeddingRejected(ValueError):
    pass


def _authorize_scope(scope: object, access_context: object) -> str:
    if not isinstance(scope, str) or not _SCOPE.fullmatch(scope):
        raise ValueError("Invalid scope")
    if not isinstance(access_context, VectorAccessContext):
        raise PermissionError("vector_access_context_required")
    project_id = access_context.project_id
    if not isinstance(project_id, str) or not _SCOPE.fullmatch(project_id):
        raise PermissionError("vector_project_identity_invalid")
    shared = access_context.shared_scopes
    if not isinstance(shared, tuple) or any(not isinstance(item, str) or not _SCOPE.fullmatch(item) for item in shared):
        raise PermissionError("vector_shared_scope_grant_invalid")
    if scope != project_id and scope not in shared:
        raise PermissionError("vector_project_scope_denied")
    return scope


def _read_embedding_config() -> dict[str, Any]:
    config = read(ROOT / _EMBEDDING_CONFIG_PATH)
    if not isinstance(config, dict) or config.get("adapter") != "sentence_transformers_local":
        raise ValueError("invalid_embedding_config")
    model_id, version, model_path, dimension = (
        config.get("model_id"), config.get("version"), config.get("model_path"), config.get("dimension")
    )
    if (not isinstance(model_id, str) or not model_id or not isinstance(version, str) or not version
            or not isinstance(model_path, str) or not model_path or Path(model_path).is_absolute()
            or ".." in Path(model_path).parts or not isinstance(dimension, int)
            or isinstance(dimension, bool) or dimension <= 0):
        raise ValueError("invalid_embedding_config")
    resolved = ROOT / model_path
    try:
        resolved.resolve(strict=False).relative_to((ROOT / "runtime/vector/models").resolve(strict=False))
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError("embedding_model_out_of_scope") from exc
    return {**config, "resolved_model_path": str(resolved)}


def _embedding_identity(config: dict[str, Any]) -> dict[str, Any]:
    path = Path(config["resolved_model_path"])
    if path.is_symlink() or not path.is_dir():
        raise EmbeddingUnavailable("embedding_model_unavailable")
    try:
        path.resolve(strict=True).relative_to((ROOT / "runtime/vector/models").resolve(strict=True))
        files = sorted(path.rglob("*"))
        if any(item.is_symlink() for item in files):
            raise ValueError("embedding_model_symlink_rejected")
        entries = [
            (item.relative_to(path).as_posix(), hashlib.sha256(item.read_bytes()).hexdigest())
            for item in files if item.is_file()
        ]
        if not entries:
            raise FileNotFoundError("embedding_model_empty")
        fingerprint = hashlib.sha256(json.dumps(entries, separators=(",", ":")).encode()).hexdigest()
    except (OSError, RuntimeError, ValueError) as exc:
        raise EmbeddingUnavailable("embedding_model_unavailable") from exc
    return {"model_id": config["model_id"], "model_version": config["version"],
            "model_fingerprint": fingerprint, "dimension": config["dimension"]}


def _load_local_embedder(config: dict[str, Any]):
    try:
        try:
            package = importlib.import_module("sentence_transformers")
        except ModuleNotFoundError as exc:
            if exc.name != "sentence_transformers":
                raise
            from engine import adam_rag
            if config != _read_embedding_config() or Path(config["resolved_model_path"]) != adam_rag.paths()[1]:
                raise
            return adam_rag.encoder()[1]
        model = package.SentenceTransformer(config["resolved_model_path"],
                                            model_kwargs={"local_files_only": True},
                                            trust_remote_code=False)
    except Exception as exc:
        raise EmbeddingUnavailable("embedding_runtime_unavailable") from exc
    return model.encode


def _embedding(config: dict[str, Any], text: str) -> tuple[list[float], dict[str, Any]]:
    identity = _embedding_identity(config)
    embedder = _load_local_embedder(config)
    try:
        raw = embedder([text])
        if hasattr(raw, "tolist"):
            raw = raw.tolist()
        vector = raw[0] if isinstance(raw, list) and len(raw) == 1 and isinstance(raw[0], list) else raw
        if hasattr(vector, "tolist"):
            vector = vector.tolist()
    except Exception as exc:
        raise EmbeddingUnavailable("embedding_runtime_unavailable") from exc
    if (not isinstance(vector, list) or len(vector) != identity["dimension"]
            or any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
                   for value in vector)):
        raise EmbeddingRejected("embedding_dimension_or_value_invalid")
    return [float(value) for value in vector], identity


def embedding_health() -> dict[str, Any]:
    """Report local embedding availability without attempting remote fallback."""
    try:
        config = _read_embedding_config()
        identity = _embedding_identity(config)
        _load_local_embedder(config)
    except EmbeddingUnavailable as exc:
        return {"status": "degraded", "reason_code": str(exc)}
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        return {"status": "unavailable", "reason_code": str(exc) if isinstance(exc, ValueError) else "embedding_config_unavailable"}
    return {"status": "ready", **identity}


def _read_config() -> dict[str, Any]:
    config = read(ROOT / _CONFIG_PATH)
    if not isinstance(config, dict):
        raise ValueError("invalid_vector_config")
    mode = config.get("mode")
    if mode == "http":
        host = config.get("host")
        port = config.get("port")
        if not isinstance(host, str):
            raise ValueError("invalid_vector_host")
        try:
            address = ipaddress.ip_address(host)
        except ValueError as exc:
            raise ValueError("vector_host_must_be_numeric_loopback") from exc
        if not address.is_loopback:
            raise ValueError("vector_host_must_be_numeric_loopback")
        if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
            raise ValueError("invalid_vector_port")
    elif mode == "embedded":
        path = config.get("path")
        if not isinstance(path, str) or not path:
            raise ValueError("invalid_embedded_path")
        store = Path(path)
        store = store if store.is_absolute() else ROOT / store
        try:
            resolved = store.resolve(strict=False)
            resolved.relative_to(ROOT.resolve(strict=True))
        except (OSError, RuntimeError, ValueError) as exc:
            raise ValueError("embedded_path_out_of_scope") from exc
        config = dict(config)
        config["path"] = str(resolved)
    else:
        raise ValueError("unsupported_vector_mode")
    return config


def _load_chromadb():
    return importlib.import_module("chromadb")


def _client_from_config(config: dict[str, Any], chromadb=None):
    module = chromadb if chromadb is not None else _load_chromadb()
    if config["mode"] == "embedded":
        return module.PersistentClient(path=config["path"])
    return module.HttpClient(host=config["host"], port=config["port"])


def _client_version(chromadb) -> str:
    version = getattr(chromadb, "__version__", None)
    if isinstance(version, str) and version:
        return version
    try:
        return metadata.version("chromadb")
    except metadata.PackageNotFoundError:
        return "unknown"


def client():
    """Construct the configured lazy client for existing vector operations."""
    return _client_from_config(_read_config())


def collection(scope, *, access_context, embedding_identity=None):
    authorised_scope = _authorize_scope(scope, access_context)
    requested_metadata = None
    if embedding_identity is not None:
        requested_metadata = {
            "rig_embedding_model_id": embedding_identity["model_id"],
            "rig_embedding_model_version": embedding_identity["model_version"],
            "rig_embedding_model_fingerprint": embedding_identity["model_fingerprint"],
            "rig_embedding_dimension": embedding_identity["dimension"],
        }
    target = client().get_or_create_collection("project_" + authorised_scope, metadata=requested_metadata)
    if requested_metadata is not None:
        existing = getattr(target, "metadata", None)
        if not isinstance(existing, dict) or any(existing.get(key) != value for key, value in requested_metadata.items()):
            raise EmbeddingRejected("embedding_model_fingerprint_mismatch")
    return target


def health() -> dict[str, Any]:
    """Report configured Chroma mode and a read-only heartbeat result."""
    try:
        config = _read_config()
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        return {
            "status": "unavailable",
            "mode": None,
            "host": None,
            "port": None,
            "client_version": None,
            "heartbeat": None,
            "endpoint_evidence": None,
            "reason_code": str(exc) if isinstance(exc, ValueError) else "vector_config_unavailable",
        }

    endpoint = None
    host = None
    port = None
    if config["mode"] == "http":
        host = config["host"]
        port = config["port"]
        host_text = f"[{host}]" if ":" in host else host
        endpoint = f"http://{host_text}:{port}"

    try:
        chromadb = _load_chromadb()
    except (ImportError, ModuleNotFoundError):
        return {
            "status": "unavailable",
            "mode": config["mode"],
            "host": host,
            "port": port,
            "client_version": None,
            "heartbeat": None,
            "endpoint_evidence": {"endpoint": endpoint, "status": "not_checked"} if endpoint else None,
            "reason_code": "chromadb_client_unavailable",
        }

    version = _client_version(chromadb)
    if config["mode"] == "embedded":
        try:
            chroma_config = importlib.import_module("chromadb.config")
        except ImportError:
            chroma_config = None
        if chroma_config is not None and getattr(chroma_config, "is_thin_client", False) is True:
            return {
                "status": "unavailable",
                "mode": "embedded",
                "host": None,
                "port": None,
                "client_version": version,
                "heartbeat": None,
                "endpoint_evidence": None,
                "reason_code": "chromadb_embedded_client_unavailable",
            }
    try:
        heartbeat = _client_from_config(config, chromadb).heartbeat()
    except Exception as exc:  # Chroma/httpx exception types vary across client versions.
        refused = _connection_refused(exc)
        return {
            "status": "degraded",
            "mode": config["mode"],
            "host": host,
            "port": port,
            "client_version": version,
            "heartbeat": None,
            "endpoint_evidence": {"endpoint": endpoint, "status": "refused" if refused else "failed"} if endpoint else None,
            "reason_code": "endpoint_refused" if refused else "heartbeat_failed",
            "error_type": type(exc).__name__,
        }

    return {
        "status": "reachable",
        "mode": config["mode"],
        "host": host,
        "port": port,
        "client_version": version,
        "heartbeat": heartbeat,
        "endpoint_evidence": {"endpoint": endpoint, "status": "reachable"} if endpoint else {"store_path": config["path"], "status": "reachable"},
        "reason_code": "heartbeat_succeeded",
    }


def _connection_refused(error: BaseException) -> bool:
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, OSError) and current.errno == errno.ECONNREFUSED:
            return True
        if "connection refused" in str(current).lower():
            return True
        current = current.__cause__ or current.__context__
    return False


def index(scope, source_id, text, *, access_context):
    authorised_scope = _authorize_scope(scope, access_context)
    if not source_id or not text:
        raise ValueError("Source and text required")
    config = _read_embedding_config()
    vector, identity = _embedding(config, text)
    target = collection(authorised_scope, access_context=access_context, embedding_identity=identity)
    target.upsert(
        ids=[source_id],
        documents=[text],
        embeddings=[vector],
        metadatas=[{"source_hash": hashlib.sha256(text.encode()).hexdigest(), "scope": scope}],
    )


def search(scope, text, *, access_context):
    authorised_scope = _authorize_scope(scope, access_context)
    config = _read_embedding_config()
    vector, identity = _embedding(config, text)
    target = collection(authorised_scope, access_context=access_context, embedding_identity=identity)
    return target.query(query_embeddings=[vector], n_results=5)

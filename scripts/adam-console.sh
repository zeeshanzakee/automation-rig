#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ "${1:-}" == disable ]]; then exec .venv/bin/python -m engine.di_owner disable; fi
export RIG_CODEX_AUTH_HOME="${RIG_CODEX_AUTH_HOME:-$HOME/.local/automation-rig-codex-auth}"
export RIG_CODEX_NODE_EXECUTABLE="${RIG_CODEX_NODE_EXECUTABLE:-$(command -v node)}"
[[ -x "$RIG_CODEX_NODE_EXECUTABLE" ]] || { echo "Node executable missing"; exit 1; }
.venv/bin/python - <<'PY'
from engine import structured_host as host
from engine import project_native as native
root=host.ROOT
host._inventory(root)
host._environment(root)
if not native.verify_checkout(root,native.git_text(root,"rev-parse","HEAD")):
    raise SystemExit("Start from the clean, committed Rig checkout.")
print("Controller and Luna inventory ready")
PY
CODEX_HOME="$RIG_CODEX_AUTH_HOME" codex -c 'cli_auth_credentials_store="file"' login status
.venv/bin/python -m engine.adam_rag check
exec .venv/bin/python -m engine.di_owner "${1:-connect}"

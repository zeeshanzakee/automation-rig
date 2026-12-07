# Automation Rig — portable bootstrap 0.1.0-dev

Approved design baseline: 68 principles, 50 decisions, 9 agents, 62 skills. This is a partial operational bootstrap, not the completed v0.1 release. All registered catalogue definitions remain planned; foundation CLI functions work independently of the future workflow runner.

## macOS / VS Code
Extract ZIP, open folder in VS Code, then run in terminal:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install 'fastapi>=0.110,<1' 'uvicorn>=0.27,<1' 'jsonschema>=4.21,<5' pytest httpx
python -m pytest -q
python -m engine.cli catalogue
python -m engine.cli create-project demo --name 'Demo Project'
python monitoring/start.py
```
Open http://127.0.0.1:8000. In separate activated terminals run `python rig-build/monitoring/start.py` (8001) and `python projects/demo/monitoring/start.py` (port in its config). Edit a backlog JSON file to see SSE updates. The bootstrap streams changed snapshots, not fine-grained replay; it polls the filesystem once per second server-side and retains last valid data in memory. No full-page reload. Independent servers share the foundation reader and require the Rig folder to remain present; standalone external deployment is planned.

## ChromaDB
Install compatible chromadb into the same venv (`python -m pip install 'chromadb>=0.5,<2'`) or configure HTTP mode in knowledge/vector/config.json for your existing server. Run `python -m engine.cli vector-health`. Default embedding function may download local model weights on first use. The adapter is provided but has not been integration-tested; project provisioning does not yet initialise collections. Do not point it at production collections until isolation tests pass. No provider enabled; no paid calls performed.

## Continue development
Initialise the Rig Git repository with `git init` and commit the baseline after reviewing it. Open AGENTS.md and rig-build/backlog.json. Select the first ready item and use your preferred coding assistant. Work in a separate Git worktree after committing baseline. Never mark catalogue entries implemented until verified. See governance/architecture.md and docs/IMPLEMENTATION_STATUS.md.

# Tool registration and permission preflight

From the candidate root, use the Rig environment.

```bash
"$HOME/AutomationRig/rig/.venv/bin/python" -m engine.commissioning_trust
"$HOME/AutomationRig/rig/.venv/bin/python" -m pytest -q tests/test_commissioning_trust.py tests/test_registry.py tests/test_dispatch.py
```

The first command prints JSON. Exit 0 means the checked declarations, bindings and synthetic denials passed. Exit 1 blocks this check. Investigate `violations`, run the registry tests for details and stop any affected commissioning path. Neither result grants execution authority or establishes operational acceptance.

The review reads the original manifest paths from `files_to_modify` on RIG-0001.22, .23, .24, .26, .27, .28, .30, .31, .32, .36 and .39 in the canonical backlog. It compares all current manifests in those eleven families, including later additions. Each result includes the manifest digest, permission declarations, effect and recovery fields, and open review reasons. `review_items` counts each flagged tool or missing historical path once. Historical mapping candidates supply comparison data only. Differences, missing original paths and incomplete planned declarations require owner review before closing those stories. Do not infer permissions from that file.

The registry checks declarations and permission vocabulary. The dispatcher schema loader validates local contracts. Active skills and tool bindings must agree with the trusted table. The host controller `process.execute` belongs only to `engine.runtime.operate` and must stay unavailable through generic dispatch. The audit calls the permission evaluator with empty synthetic grant layers for each declared permission and one undeclared probe per tool. A separate test exercises a denied architecture inventory request through the dispatcher's authorisation-only path. No live grant store, tool execution, agent activation or project mutation is needed.

Use the deployment source and the actual operator workflow for independent evidence of resource scope, intended effects, recovery and positive authorisation. Keep planned tools inactive. An unresolved historical difference must remain visible even if the current binding passes.

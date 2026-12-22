"""Finite, exact intake intent rules (RIG-0001.44 / RIG-0005.22).

Input-only; do not load a rule file, search a workspace, evaluate regex from the
caller or invoke a model. The caller supplies and validates the target separately.
"""
from collections.abc import Mapping

_RULES = {
    "new project": "new_project", "create project": "new_project", "create a new project": "new_project",
    "enhance project": "enhancement", "project enhancement": "enhancement",
    "fix defect": "defect", "report defect": "defect",
    "build rig": "rig_build", "improve rig": "rig_build",
    "fix rig defect": "rig_defect",
    "update requirements": "requirements_update",
    "update backlog": "backlog_update",
    "assess project": "assessment", "assessment": "assessment",
    "maintenance": "maintenance", "weekly review": "maintenance",
}
def run(payload, context):
    del context
    if not isinstance(payload, Mapping) or set(payload) != {"text"}:
        return {"status": "rejected", "intent": None, "rule_id": None}
    text = payload["text"]
    if not isinstance(text, str) or not text.strip() or len(text) > 2000 or any(ord(c)<32 for c in text):
        return {"status": "rejected", "intent": None, "rule_id": None}
    normalized = " ".join(text.casefold().strip().split())
    intent = _RULES.get(normalized)
    if intent is None:
        return {"status": "unmatched", "intent": None, "rule_id": None}
    return {"status": "matched", "intent": intent, "rule_id": "adam-v1:" + normalized.replace(" ", "-")}

# Proposal: SD-029 capability permission vocabulary

**Status: Proposed — requires explicit architecture approval**  
**Parent backlog item:** RIG-0001  
**Subtask:** RIG-0001.2

## Context

Approved SD-029 requires capability permissions, SD-022 groups tools by capability, and SD-034 requires declared side effects. The current tool manifests have no permission field, and the approved decision register does not define permission names or their granularity. A schema enum or per-tool mapping would therefore choose policy that has not yet been approved.

## Constraints

- Keep tool permissions declarative and validated before any tool activation.
- Permission checks must be capability based and enforceable by a future invocation boundary.
- Do not infer or grant permissions from a tool's directory, execution classification, or planned status.
- Preserve least privilege and make writes, external processes, AI calls, and network access distinguishable where required.
- Keep existing planned manifests valid until a reviewed mapping is ready.

## Options

1. **Capability-only names**, such as `filesystem` or `git`. This is compact but does not distinguish read from write or other consequential actions.
2. **Capability plus action names**, such as `filesystem.read` and `filesystem.write`. This maps naturally to capability groups and supports narrower grants, but requires a reviewed action vocabulary for each group.
3. **Operation-specific names**, such as `filesystem.atomic_write` or `git.worktree.create`. This gives the narrowest grants but couples permission identifiers to tool operations and increases policy maintenance.

## Recommendation

Adopt capability plus action names with a bounded, versioned vocabulary. Define common actions and any capability-specific actions in a dedicated permission contract; require each tool manifest to list zero or more declared permissions and side effects. Resolve the exact allowed values and whether read-only planned tools may omit permissions before schema enforcement. Do not infer permission grants from tool IDs.

## Approval required

The recommendation is not approved. An authorised architecture owner must select the granularity and approve the vocabulary before RIG-0001.3 adds permission enums to schemas or tool definitions.

## Resolution — approved

EXT-006 explicitly approves capability plus action names, scoped grants, default deny, independent human approvals and no self-grant. Authoritative vocabulary: `rig-build/architecture/permission-vocabulary.json`. Original proposal above is historical. Implementation remains pending.

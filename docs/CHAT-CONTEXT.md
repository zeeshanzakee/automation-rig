# Patch 29 • Conversational retrieval

The candidate changes the chat side of RIG-0002.6. RIG-0008.16 remains separate for native coding context. No change to the adam-chat v1 schemas, grants, gateway budget, embedding model, vector namespace, approval requirements or authoritative backlog status follows from these tests.

## Operator check

Start a new owner chat preview in the intended workspace and thread. Review the policy, exact document list, route and call allowance before opening. Existing history remains visible. Pre-upgrade tickets cannot send under the changed policy. Source changes require a fresh preview, including changes outside the excerpt.

For an authorised Rig Build rehearsal, ask Mary for `@Mary RIG-0024.24 acceptance criteria`. Check the citation against the current backlog and all eight criteria on the Patch 28 baseline. Ask `@Mary RIG-0024.24 criteria from 5` for the fifth and subsequent criteria. Each message is a new, independently budgeted turn. Numbers start at 1. This is an explicit selector against the current source revision. It is never a model-initiated continuation. Try a distinctive term from an acceptance criterion under Khwarizmi. Exact and qualified lexical matches need no embedding worker.

Use one to four full IDs or positional references, such as `backlog.json#20.24`. Ambiguous, missing or inaccessible IDs in a populated corpus stop with a generic gap. Narrow oversized queries or split multiple IDs. A single value too large to fit remains a gap. When no canonical documents exist, owner consultation can still proceed without an excerpt and with an explicit unresolved notice. Check submitted facts manually. A citation never proves a test or an approval.

## Processing and privacy

The private ticket binds the controller, policy version, document byte hashes and complete exposable records. Only functional requirements, backlog and architecture decisions can contribute excerpts. The compiler reads no references from their content. The policy allowlist in `engine/chat_context.py` includes identity, intent, criteria, tests, planning, links, implementation and readiness. It withholds unsafe fields and excludes rows blocked by the previous screening policy. The ephemeral snapshot is capped at 900 rows, 64 KiB per record and 2 MiB total. A discovery card has at most 720 UTF-8 bytes. Only cards and permitted thread notes enter the existing semantic fallback. The vector backend receives no full projection.

Explicit fields lead, followed by role defaults for general questions. In each JSON source, `included` contains verbatim values. `withheld` lists disallowed or malformed fields. `omitted` marks absent portions of available fields. For criteria, start and end are zero-based and end-exclusive. Other lists use [included count, total count]. A scalar marked 1 was omitted. `partial` describes the entire approved record. A requested group may still be complete when unrelated fields are omitted.

A broad excerpt gets at most 1,200 serialized bytes. The entire source array gets at most 6,000 bytes, history 2,000 bytes and complete input 10,500 bytes. Both gateway payload and serialized CLI prompt plus schema must fit the unchanged 16,384-byte limit. The private turn request stores input, hash provenance, list ranges and local size measurements. Keep this file private. Actual usage belongs in the central ledger.

## Reproducible offline checks

Run `python -m pytest -q tests/test_chat_context.py tests/test_adam_chat.py`. The host tests inject a synthetic adapter and temporary authority. They test registered execution, denial and tampering without spending provider quota. A live Mac provider/usage test and isolated Chroma check still require owner authority and independent review.

Against Patch 28 data from 5837041 with the Patch 29 equipment prompt, the old 720-character reduction lost 521 acceptance entries across 97 subtasks and one parent. Across the same approved backlog and functional requirements, 412 records occupied 1,109,276 projection bytes. Compiling individual requests for each record returned 1,357 of 1,357 available criteria in aggregate. These are offline input checks. No model or embedding calls were made.

| Sample | Records | Input bytes | Canonical provider bytes | CLI plus schema bytes |
|---|---:|---:|---:|---:|
| @Mary RIG-0024.24 acceptance criteria | 1 | 3245 | 5356 | 5513 |
| @Mary RIG-0002.6 acceptance criteria | 1 | 1288 | 3399 | 3556 |
| @Noah compare RIG-0002.6 and RIG-0024.24 | 2 | 6117 | 8233 | 8394 |
| Which measures cover deployment failure and rollback? | 4 | 4928 | 6956 | 7125 |
| @Mary RIG-0024.24 criteria from 5 | 1 | 2015 | 4126 | 4283 |
| First query with four 400-character ASCII memories | 1 | 4856 | 6967 | 7127 |

The first provider payload yields a rough local text estimate of 1,339 using canonical bytes divided by four and rounded up. This says nothing about billed tokens or savings. Sizes are observations for the stated source. They may change as the backlog and policy evolve.

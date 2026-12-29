# Patch 26 • Talk to Adam

This candidate targets the Patch 25 tree 6368b714e712838ef33138388559fde0d9ea4582.
The central owner console runs registered intake.interpret through the structured
gateway and the existing isolated subscription Codex CLI. It needs the existing
private state and approvals databases, checkout grant inventory, dedicated Codex
login and available authorised Luna interpret profile. No API key is needed.

## Install and verify on Apple silicon

Run from the Rig root with the existing Python 3.12 environment and the existing
Chroma HTTP client and server listening on 127.0.0.1 port 8000. Run as your
regular account. Provision once before publishing.

    .venv/bin/python -m engine.adam_rag provision

This downloads binary packages from PyPI into adam-minilm-v1 under the shared
state directory. The four direct dependencies are version pinned. Transitive
wheels are resolved by pip. The worker downloads only selected files of
sentence-transformers/all-MiniLM-L6-v2 revision c9745ed1d9f207416be6d2e6f8de32d1f16199bf
from Hugging Face, checks the safetensors SHA-256, module layout and file list,
and tests offline loading before installing under the ignored runtime/vector/models
directory. It does not replace existing model files, change the main virtual
environment or restart Chroma. A mismatched install needs investigation.
After a network interruption rerun provision. Setup caches downloads on disk.
For a repeatable local check run

    .venv/bin/python -m engine.adam_rag check

Expect rag_ready, dimension 384, semantic_probe passed and zero provider calls.
The test creates a random temporary collection, queries it and removes it.
Encoding is offline and CPU-only. There is no remote embedding fallback.
The main environment need not import torch or sentence_transformers.

## Use

After committing, stop any previous monitor on port 9000 and run

    bash scripts/adam-console.sh

Open http://127.0.0.1:9000/intelligence and use the owner control tab. Enter
the token printed locally. Never put it in a chat message. Choose a workspace
ID, then Review chat access and Authorise chat. A new ID starts an idea
conversation without creating a project. Use Load conversation after a restart.
For a commissioning exercise try showcase-csv and ask about REQ-001, then ask
a differently worded question about money and grouping. Check the retrieval
mode and references. Check a different workspace has no access to those turns.
Use Revoke chat and verify no more calls can be made on that session.

A session lasts up to 48 hours from preview, with at most 12 model turns,
one attempt each. Each call has a 16,384 input and 2,048 output token budget,
120 seconds and no paid fallback. A failed or interrupted reservation pauses
the session. Check the usage ledger before starting another session. No automatic
replay. A changed checkout or source manifest requires fresh review.
Revocation stops new calls and requests cancellation of in-flight work.
It cannot retract data already sent.

Codex receives your message, bounded same-workspace history, summary and up to
four scoped excerpts. Do not enter secrets or sensitive project data. Pattern
filters are incomplete. History, including requests, is retained on disk under
adam-chat in shared state with private file permissions. Revocation retains
history for later sessions. The UI loads up to 48 successful turns.
Use /remember followed by a short note (360 characters maximum) to include it
in conversation and retrieval. This consumes a turn. The latest four notes
and four recent turns are considered for prompt memory, subject to byte limits.
The rolling summary is model-generated and can contain mistakes.

Exact IDs and word matches take priority. On a semantic fallback Adam syncs
the scoped index from selected requirements, backlog, architecture decisions
and saved notes among the last 64 turns. Long entries may be reduced to ID,
title and status. The index stores embeddings, identifiers, references and
hashes. Only current manifest matches are admitted. Old rows are removed on
the next semantic sync, not immediately on file deletion. Treat the local
Chroma server as private. A degraded lookup can still send the owner's question
to Codex without vector results. First indexing can take longer.
The weekly duplicate-title report refreshes on access. Use Review knowledge
or /review for the local report without a model call.

Specialist suggestions are advisory. A compatible local records brief can
populate the existing build form. Check the form and preview the goal separately.
Chat cannot implement, merge, alter requirements, approve quality or deploy.
Native Mac setup, live model answers and release remain separately verifiable.

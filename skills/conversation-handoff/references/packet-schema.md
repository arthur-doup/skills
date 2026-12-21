# Handoff Packet Schema & Anti-Loss Rules

## Token Budget Targets

| Tier | Loaded at Boot? | Budget | Purpose |
| :--- | :---: | :--- | :--- |
| **Tier 0 (`boot.md`)** | Yes | **700–1,400 tokens** (soft cap 1,800) | Irreducible state, anchors, dead ends, pointers, next action |
| **Tier 1 (`dossier.md`)** | No (0 tokens) | Unbounded (structured) | Overflow depth for complex/multi-topic sessions |
| **Tier 2 (`forensic_index.json` + `transcript.jsonl`)** | No (0 tokens) | Zero boot cost | 100% lossless step/keyword recovery across full lineage |

## Compression Discipline (Zero Loss, Zero Bloat)

1. **Pointers over Payloads:** Never copy file contents, long diffs, or existing Artifact `.md` text into Tier 0. Write `` `path/to/file.ts:42-88` (handles JWT refresh) `` or `` `artifact: implementation_plan.md` ``.
2. **Dead Ends Save the Most Tokens:** Always capture rejected designs and failed debug attempts in `<immutable_anchors>` as `Dead End (DO NOT RETRY): X -> failed because Y`. Without this, the new chat frequently burns 10–30k tokens rediscovering the same dead end.
3. **Preserve Exact Literals:** Never paraphrase UUIDs, error codes, port numbers, branch names, CLI flags, API endpoints, or user-chosen names.
4. **Never Drop Side Threads:** Secondary topics, "let's revisit later" notes, and unanswered questions MUST go into `<open_threads>` (1 bullet each).
5. **Anchored Iterative Chaining (`A -> B -> C`):** When `prepare` outputs a `PRIOR HANDOFF LINEAGE` block, copy its `<immutable_anchors>` verbatim at the top of the new `<immutable_anchors>` and append new anchors underneath. Only remove a prior anchor if the user explicitly revoked it (and note the revocation in `<decisions_and_rationale>`).
6. **Zero Secrets:** Never write raw API keys, passwords, Bearer tokens, or private keys — write only variable names (`STRIPE_SECRET_KEY`, `DATABASE_URL`). `commit` also enforces deterministic redaction as a second layer of defense.

## Tier 1 Warm Dossier Template (`dossier.md`)

Only create `dossier.md` when the conversation has overflow details that would push Tier 0 over ~1,500 tokens:

```markdown
# Handoff Warm Dossier — <Topic>

## 1. Detailed Workstreams & Technical Context
- [Workstream A]: key architecture notes, invariants, schema details

## 2. Investigated Failures & Exact Error Logs
- [Error/Bug]: exact stack/status, root cause confirmed vs disproven hypotheses

## 3. Verbatim Key User Directives
- Turn N: "[exact critical quote when wording matters]"

## 4. Detailed Verification & Environment Notes
- Commands, test matrices, external dependencies, branch/migration caveats
```

Keep headings scannable so the target chat can read ONLY the specific section it needs (`read_file` with `StartLine`/`EndLine`).

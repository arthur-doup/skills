# Architecture, CLI Flags & Multi-Hop Reference

## Storage Layout

All handoff bundles are persisted locally under `$ANTIGRAVITY_APP_DATA_DIR/handoffs/`:

```text
$ANTIGRAVITY_APP_DATA_DIR/handoffs/
├── index.json                                # Most recent 200 handoffs (newest first)
└── <YYYYMMDD-HHMMSS>_<slug>_<src8>/
    ├── boot.md                               # Exact Tier 0 Hot Boot payload sent/imported
    ├── dossier.md                            # Optional Tier 1 Warm Dossier (if created)
    └── forensic_index.json                   # Tier 2 step map, lineage, git & token telemetry
```

## CLI Reference (`scripts/handoff_engine.py`)

### `prepare`
Extracts deterministic context directly from `transcript.jsonl` (+ selective `transcript_full.jsonl` recovery for truncated user turns and `ask_question` answers), adaptive `git` state, brain artifacts, `.user_uploaded/`, `scratch/`, and subagents.

```bash
python handoff_engine.py prepare [--source current|latest|<id|prefix>] [--mode auto|audit|digest] [--cwd .] [--no-git] [--format compact|json]
```

- `audit` (auto-selected for `current`): Emits compact anti-amnesia ledger (~350–700 tokens) while keeping your live KV-cache untouched.
- `digest` (auto-selected for other chats): Also includes condensed assistant conclusions with large code blocks collapsed to step pointers.

### `commit`
Validates Tier 0 sections, runs deterministic secret redaction, injects verified `<archive_pointers>`, persists the bundle, spawns the new Antigravity conversation via `ConversationService/CreateConversation`, and tags the source chat (`handed-off`) without overwriting existing tags.

```bash
python handoff_engine.py commit \
  --boot-file <path> \
  [--dossier-file <path>] \
  [--source current|<id>] \
  [--title "Handoff: ..."] \
  [--slug my-topic] \
  [--mode standby|auto] \
  [--model <model-id|pro|flash|flash_lite>] \
  [--no-spawn] \
  [--archive-source] \
  [--no-tag-source] \
  [--cwd .] [--no-git]
```

- **Model Fallback:** If `--model` (or source chat's detected model) is rejected with HTTP 400 by `CreateConversation`, the client automatically retries using the matching tier alias (`pro`, `flash`, or `flash_lite`).
- **Sandbox Fallback:** If loopback HTTP to `ANTIGRAVITY_LS_ADDRESS` is blocked by terminal sandbox, `commit` still persists the full bundle and returns `portable_import_hint` + a clear warning.

### `lookup` (Tier 2 Zero-Loss Forensic Retrieval)
Used inside the target chat ONLY when a specific detail is missing from Tier 0/Tier 1:

```bash
# 1. Inspect compact turn-to-step map (~150 tokens)
python handoff_engine.py lookup --handoff <id|latest> --index

# 2. Search a keyword across the entire multi-hop lineage (Chat C -> B -> A)
python handoff_engine.py lookup --handoff <id|latest> --query "webhook"

# 3. Read an exact step range (hard-capped at --max-chars 6000 by default)
python handoff_engine.py lookup --handoff <id|latest> --steps 14-18 [--full] [--ancestor <conv-prefix>]
```

### `list` & `import-payload`

```bash
python handoff_engine.py list --kind handoffs --project current --limit 10
python handoff_engine.py list --kind conversations --project current --limit 10
python handoff_engine.py import-payload --handoff latest
```

## Multi-Hop Chaining (`Chat A -> Chat B -> Chat C`)

1. `commit` embeds `handoff_id`, `source_conversation_id`, `chain_depth`, and `lineage="idA,idB"` in `<handoff_packet ...>`.
2. When Chat B later runs `prepare`, `transcript_parser.py` parses Turn 1's `<handoff_packet>`, extracts `<immutable_anchors>` verbatim, increments `chain_depth`, and preserves the full `lineage` list.
3. In Chat C, `lookup --query` searches Chat B and automatically cascades to Chat A's `transcript.jsonl`, guaranteeing lossless recall even across long chains of sessions.

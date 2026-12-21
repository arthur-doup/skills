---
name: conversation-handoff
description: >-
  Execute a zero-loss, minimal-token handoff of an Antigravity conversation into
  a brand-new chat (or import a previous conversation/handoff into the current
  chat). Uses deterministic Python preprocessing (0 LLM tokens), a 3-tier
  Hot/Warm/Cold context architecture, immutable anchor chaining (A->B->C),
  secret redaction, and Antigravity's native ConversationService API. Trigger
  when the user runs /conversation-handoff or asks to hand off, migrate,
  continue in a new chat, import a previous chat, or preserve full context with
  minimal tokens.
---

# Conversation Handoff (Zero-Loss, Minimal-Token)

Transfer an Antigravity conversation to a fresh chat with **0% context loss** and **95–98% token reduction** using three progressive tiers:

- **Tier 0 — Hot Boot (~700–1,400 tokens):** High-density XML/Markdown packet sent in Turn 1 of the new chat.
- **Tier 1 — Warm Dossier (0 tokens at boot):** Optional `dossier.md` on disk for overflow details in long/multi-topic sessions, read strictly on demand.
- **Tier 2 — Cold Forensic Archive (0 tokens at boot):** Original `transcript.jsonl` + `transcript_full.jsonl` indexed by turn/step with surgical `lookup` across multi-hop chains.

All scripts live alongside this skill in `./scripts/handoff_engine.py` (Python 3 stdlib, UTF-8 safe).

---

## Mode Router

Inspect the user's request and pick ONE path immediately:

| User Intent | Path |
| :--- | :--- |
| Hand off **current** conversation (`/conversation-handoff`, "faça handoff", "passar para novo chat") | **Path A: Live Export** |
| Hand off **another** conversation (`/conversation-handoff from <id\|latest>`, "trazer chat anterior") | **Path B: Cold Export** |
| **Import** a saved handoff into *this* chat (`/conversation-handoff import [id\|latest]`) | **Path C: Manual Import** |
| **List** saved handoffs or recent chats (`/conversation-handoff list`) | **Path D: List** |

Optional flags the user may mention:
- `--auto` → Target chat starts executing `<next_action>` immediately (default is **Standby**: confirms absorption in 3–5 bullets with zero tool calls and waits).
- `--no-spawn` / "só gerar arquivo" → Persist bundle + give portable paste block without calling `CreateConversation`.
- `--model <id|pro|flash|flash_lite>` → Override target chat model (default: source chat's last model).
- `--archive` → Archive the source chat after successful handoff.

---

## Path A: Live Export (Current Chat — 3 Tool Calls Total)

Take advantage of your warm KV-cache. Never re-read `transcript.jsonl` manually.

### Step 1 — Deterministic Audit Manifest (0 LLM tokens spent parsing)

Run:
```bash
python "<skill_dir>/scripts/handoff_engine.py" prepare --source current --mode audit
```
*(Replace `<skill_dir>` with this skill's absolute directory, e.g. `~/.agents/skills/conversation-handoff`.)*

Read the compact output carefully. It guarantees zero amnesia on:
- Every verbatim user turn + `ask_question` Q&A decision (even if earlier turns were compacted).
- **Prior `<immutable_anchors>`** if this chat was itself spawned from an earlier handoff (**copy them verbatim** — never re-paraphrase pinned anchors!).
- Adaptive workspace ground truth: mutated files, command pass/fail status, latest `update_steps` checklist, git branch/dirty delta, brain artifacts, uploads, and subagents.

### Step 2 — Draft Tier 0 Hot Boot (+ Optional Tier 1 Dossier)

Write the Tier 0 draft to `<Artifact Directory Path>/scratch/handoff_boot_draft.md` using `write_file`.

Follow this exact structure (**target 700–1,400 tokens; hard ceiling ~1,600 tokens** — zero narrative filler, pointers instead of pasted code):

```xml
<goal_and_status>
- Objective: [Exact North Star goal + scope]
- Language: [User's language, e.g. pt-BR]
- State: [Done items] | [In progress] | [Blocked, if any]
</goal_and_status>

<immutable_anchors>
<!-- If PRIOR HANDOFF LINEAGE appeared in prepare, copy prior anchors verbatim first, then append new ones -->
- Rule/Pref: [Non-negotiable user constraints, coding/tone rules, exact requirements]
- Dead End (DO NOT RETRY): [Rejected approach or failed fix -> exact reason/error]
</immutable_anchors>

<decisions_and_rationale>
- [Decision] -> Why: [rationale] | Tradeoff: [what was rejected/accepted]
</decisions_and_rationale>

<ground_truth>
- Identifiers/Env: [Exact IDs, URLs, env var NAMES only — NEVER secret values]
- Workspace/Git: [Branch, HEAD, dirty/mutated files as `path:line` pointers — only if applicable]
- Verification: [Last build/test/command pass/fail status]
- Artifacts/Uploads/Subagents: [Exact paths or `conversation://<id>` pointers — NEVER inline their contents]
</ground_truth>

<open_threads>
- [Every unresolved question, secondary topic, deferred idea, or pending approval — none dropped]
</open_threads>

<next_action>
- [Single unambiguous entry point for the target chat]
</next_action>
```

*(Note: Do NOT hand-write `<archive_pointers>` — `commit` injects exact verified paths, lineage, and lookup commands deterministically.)*

**When to ALSO write `<Artifact Directory Path>/scratch/handoff_dossier_draft.md` (Tier 1 Warm Dossier):**
- Only if the session has >10 turns, multiple complex workstreams, critical stack traces, or detailed specs that would push Tier 0 over ~1,500 tokens. Keep Tier 0 lean and offload secondary depth to Tier 1! (See [packet-schema.md](./references/packet-schema.md) if you need the Tier 1 template.)

### Step 3 — Commit, Redact, Persist & Spawn

Run:
```bash
python "<skill_dir>/scripts/handoff_engine.py" commit \
  --boot-file "<artifact_dir>/scratch/handoff_boot_draft.md" \
  --title "Handoff: <Concise Topic>" \
  --slug "<kebab-slug>" \
  --mode standby
```
Add `--dossier-file "<artifact_dir>/scratch/handoff_dossier_draft.md"` if you created Tier 1, `--mode auto` if user requested autonomous continuation, `--no-spawn` if manual-only, `--model <x>` if specified, or `--archive-source` if requested.

**Sandbox note:** If `commit` reports `ConversationService was blocked by terminal sandbox`, inform the user or rerun ONLY `commit` outside sandbox if appropriate, and always provide the saved `boot.md` + portable import command.

### Step 4 — Report Concisely to User

Output a tight confirmation block containing:
1. Clickable link to the new chat: `[Continuar na nova conversa](conversation://<target_conversation_id>)` (if spawned).
2. Token telemetry: `~<source_peak> → ~<boot_tokens> tokens (<reduction_pct>% de redução)` + `chain_depth` + redaction count (if >0).
3. Mode active (`Standby` vs `Auto`) + effective model.
4. Fallback portable import command (`/conversation-handoff import <handoff_id>`) and bundle path.

---

## Path B: Cold Export (Another Conversation)

1. If the user didn't give an ID, run `python "<skill_dir>/scripts/handoff_engine.py" list --kind conversations --limit 10` so they (or you) can pick the right `conversation_id`.
2. Run:
   ```bash
   python "<skill_dir>/scripts/handoff_engine.py" prepare --source <conversation-id|latest> --mode digest
   ```
   `digest` strips thinking traces and collapses large code dumps (85–95% noise removal). If a specific step looks crucial and was truncated, run `lookup --conversation <id> --steps X-Y --full` before drafting.
3. Follow **Path A Steps 2–4**, passing `--source <conversation-id>` to `commit`.

---

## Path C: Manual Import (Into Current Chat)

1. Run:
   ```bash
   python "<skill_dir>/scripts/handoff_engine.py" import-payload --handoff <id|latest>
   ```
   *(If no ID given and the user wants to choose, run `list --kind handoffs` first.)*
2. Adopt the returned `<handoff_packet>` as active session state.
3. Respect its mode: in **Standby**, confirm absorption in 3–5 concise bullets without opening Tier 1/Tier 2 files; in **Auto**, proceed straight to `<next_action>`.

---

## Path D: List Handoffs or Conversations

Run:
```bash
python "<skill_dir>/scripts/handoff_engine.py" list --kind handoffs --project current --limit 10
```
Use `--kind conversations` to list Antigravity chats or `--project all` across all workspaces.

---

## Deep References (Read Only When Needed)

- Tier 0/Tier 1 schema rules, anti-loss verification checklist, and token budget discipline: [references/packet-schema.md](./references/packet-schema.md)
- All CLI flags, multi-hop chaining (`A -> B -> C`), Tier 2 forensic lookup examples, and troubleshooting: [references/architecture-and-flags.md](./references/architecture-and-flags.md)

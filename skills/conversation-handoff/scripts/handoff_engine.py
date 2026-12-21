#!/usr/bin/env python3
"""Deterministic Antigravity Conversation Handoff Engine (Zero-Loss, Minimal-Token).

Subcommands:
  prepare         Extract zero-token deterministic audit/digest manifest from a conversation.
  commit          Validate, redact, persist Tier 0/1/2 bundle, spawn new chat, and return link.
  lookup          Surgical Tier 2 forensic retrieval (index, step range, or multi-hop search).
  list            List saved handoff bundles or Antigravity conversations.
  import-payload  Print a saved handoff's Tier 0 boot payload for manual import.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Ensure sibling helper modules resolve regardless of CWD.
_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from antigravity_api import ApiError, ConversationServiceClient  # noqa: E402
from redactor import redact_text  # noqa: E402
from transcript_parser import (  # noqa: E402
    TranscriptSummary,
    lookup_steps,
    parse_transcript,
    search_transcript,
)
from workspace_probe import probe_brain_artifacts, probe_git  # noqa: E402

_REQUIRED_TAGS = (
    "goal_and_status",
    "immutable_anchors",
    "decisions_and_rationale",
    "ground_truth",
    "open_threads",
    "next_action",
)
_HANDOFF_WRAPPER_RE = re.compile(
    r"^\s*<handoff_packet\b[^>]*>([\s\S]*?)</handoff_packet>\s*$"
)
_ARCHIVE_BLOCK_RE = re.compile(
    r"<archive_pointers>[\s\S]*?</archive_pointers>", re.MULTILINE
)
_SLUG_RE = re.compile(r"[^a-z0-9]+")
_BOOT_SOFT_BUDGET_TOKENS = 1800
_MAX_INDEX_ENTRIES = 200


def get_app_data_dir(override: str | None = None) -> Path:
    raw = (override or os.environ.get("ANTIGRAVITY_APP_DATA_DIR", "")).strip()
    if raw:
        return Path(raw)
    return Path.home() / ".gemini" / "antigravity"


def get_handoffs_dir(app_data_dir: Path) -> Path:
    return app_data_dir / "handoffs"


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, math.ceil(len(text) / 3.8))


def sanitize_slug(value: str, fallback: str = "session") -> str:
    slug = _SLUG_RE.sub("-", value.lower()).strip("-")
    return slug[:36] or fallback


def _load_index(handoffs_dir: Path) -> list[dict[str, Any]]:
    idx_path = handoffs_dir / "index.json"
    if not idx_path.exists():
        return []
    try:
        data = json.loads(idx_path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def _save_index(handoffs_dir: Path, entries: list[dict[str, Any]]) -> None:
    handoffs_dir.mkdir(parents=True, exist_ok=True)
    idx_path = handoffs_dir / "index.json"
    idx_path.write_text(
        json.dumps(entries[:_MAX_INDEX_ENTRIES], indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def resolve_conversation_id(
    source_arg: str, app_data_dir: Path, api: ConversationServiceClient
) -> str:
    """Resolve 'current', 'latest', full UUID, or unique UUID prefix."""
    current_id = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
    arg = (source_arg or "current").strip()

    if arg.lower() == "current":
        if not current_id:
            raise SystemExit(
                "Error: ANTIGRAVITY_CONVERSATION_ID is not set; pass --source <conversation-id>."
            )
        return current_id

    brain_root = app_data_dir / "brain"
    if arg.lower() == "latest":
        if api.is_configured():
            try:
                proj = os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip() or None
                convs = api.list_conversations(project_id=proj, page_size=10)
                for conv in convs:
                    cid = str(conv.get("id", ""))
                    if cid and cid != current_id:
                        return cid
            except ApiError:
                pass
        if brain_root.exists():
            candidates = sorted(
                (p for p in brain_root.iterdir() if p.is_dir() and p.name != current_id),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if candidates:
                return candidates[0].name
        raise SystemExit("Error: No previous conversations found.")

    direct = brain_root / arg
    if direct.exists() and direct.is_dir():
        return arg

    if brain_root.exists():
        matches = [
            p.name
            for p in brain_root.iterdir()
            if p.is_dir() and p.name.lower().startswith(arg.lower())
        ]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise SystemExit(
                f"Error: Ambiguous conversation prefix '{arg}': {', '.join(matches[:5])}"
            )
    return arg


def resolve_handoff_entry(
    handoff_arg: str, handoffs_dir: Path
) -> dict[str, Any]:
    entries = _load_index(handoffs_dir)
    if not entries:
        raise SystemExit(f"Error: No handoffs recorded in {handoffs_dir / 'index.json'}.")

    arg = (handoff_arg or "latest").strip()
    if arg.lower() == "latest":
        cur_proj = os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip()
        if cur_proj:
            for item in entries:
                if item.get("project_id") == cur_proj:
                    return item
        return entries[0]

    for item in entries:
        if item.get("handoff_id") == arg:
            return item

    matches = [
        item
        for item in entries
        if str(item.get("handoff_id", "")).lower().startswith(arg.lower())
        or str(item.get("source_conversation_id", "")).lower().startswith(arg.lower())
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        ids = ", ".join(str(m.get("handoff_id")) for m in matches[:5])
        raise SystemExit(f"Error: Ambiguous handoff ref '{arg}': {ids}")
    raise SystemExit(f"Error: Handoff '{arg}' not found.")


def _fetch_conversation_meta(
    api: ConversationServiceClient, conv_id: str
) -> dict[str, Any]:
    if not api.is_configured():
        return {}
    try:
        return api.get_conversation(conv_id)
    except ApiError:
        return {}


def _format_prepare_compact(
    *,
    source_id: str,
    mode: str,
    meta: dict[str, Any],
    summary: TranscriptSummary,
    git_info: dict[str, Any] | None,
    brain_artifacts: dict[str, list[dict[str, Any]]],
    brain_dir: Path,
) -> str:
    title = (
        meta.get("annotations", {}).get("title")
        or meta.get("state", {}).get("summary", "")[:80]
        or "(untitled)"
    )
    project_id = (
        meta.get("metadata", {}).get("projectId")
        or os.environ.get("ANTIGRAVITY_PROJECT_ID", "")
    )
    lines: list[str] = [
        f"# HANDOFF PREPARE MANIFEST (mode={mode})",
        f"- source_conversation_id: `{source_id}`",
        f"- title: {title}",
        f"- project_id: `{project_id or 'none'}`",
        f"- detected_model: `{summary.last_model or 'unknown'}`",
        f"- steps: {summary.total_steps} | peak_ctx: ~{summary.peak_context_tokens:,} tok | latest_ctx: ~{summary.latest_context_tokens:,} tok",
        f"- compaction_detected: `{str(summary.compaction_detected).lower()}`",
        f"- brain_dir: `{brain_dir}`",
    ]

    if summary.compaction_detected:
        lines.append(
            "- WARNING: Earlier context compaction detected. Rely on the Verbatim User Ledger below (and `lookup` if needed) so early constraints are NOT lost."
        )

    if summary.lineage is not None:
        lin = summary.lineage
        lines.extend(
            [
                "",
                "## PRIOR HANDOFF LINEAGE (MUST PRESERVE ANCHORS VERBATIM)",
                f"- parent_handoff_id: `{lin.parent_handoff_id}`",
                f"- next_chain_depth: {lin.chain_depth}",
                f"- lineage_ids: `{', '.join(lin.lineage_ids)}`",
                "```xml",
                "<immutable_anchors>",
                lin.pinned_anchors,
                "</immutable_anchors>",
                "```",
            ]
        )

    lines.append("")
    lines.append("## VERBATIM USER TURNS (ANTI-AMNESIA LEDGER)")
    if not summary.user_turns:
        lines.append("- (no USER_INPUT steps found)")
    else:
        for turn in summary.user_turns:
            text = turn.text
            if turn.turn_index == 1 and summary.lineage is not None:
                text = f"[Booted from handoff `{summary.lineage.parent_handoff_id}` — anchors pinned above]"
            elif len(text) > 1200:
                text = (
                    f"{text[:800]}\n...[trimmed — lookup --steps {turn.step_index}-{turn.step_index} --full]...\n{text[-250:]}"
                )
            lines.append(f"### Turn {turn.turn_index} (step {turn.step_index})")
            lines.append(text)

    if summary.qa_pairs:
        lines.append("")
        lines.append("## INTERACTIVE Q&A DECISIONS (ask_question)")
        for qa in summary.qa_pairs:
            q_str = " | ".join(qa.questions) if qa.questions else "(questions)"
            lines.append(f"- step {qa.step_index} Q: {q_str}")
            lines.append(f"  A: {qa.answers}")

    if summary.latest_checklist:
        lines.append("")
        lines.append("## LATEST TASK CHECKLIST (update_steps)")
        for item in summary.latest_checklist:
            lines.append(f"- [{item['status']}] {item['title']}")

    if summary.mutated_files:
        lines.append("")
        lines.append("## FILES MUTATED IN SESSION")
        for mf in summary.mutated_files:
            tag = " [artifact]" if mf.is_artifact else ""
            lines.append(f"- `{mf.path}` ({mf.action} @ step {mf.step_index}){tag}")

    if summary.commands:
        lines.append("")
        lines.append("## RECENT COMMANDS & VERIFICATION")
        for cmd in summary.commands:
            status = f"exit={cmd.exit_code}" if cmd.exit_code is not None else "exit=?"
            line = f"- step {cmd.step_index} [{status}] {cmd.summary} :: `{cmd.command_preview}`"
            if cmd.error_tail:
                line += f"\n  error_tail: {cmd.error_tail}"
            lines.append(line)

    if git_info is not None:
        lines.append("")
        lines.append("## GIT SNAPSHOT (ADAPTIVE)")
        lines.append(
            f"- repo: `{git_info['repo_root']}` | branch: `{git_info['branch']}` @ `{git_info['head']}` | dirty: {git_info['dirty_count']}"
        )
        if git_info["dirty_files"]:
            lines.append("- dirty_files:")
            for df in git_info["dirty_files"]:
                lines.append(f"  - `{df}`")
            if git_info["dirty_overflow"]:
                lines.append(f"  - ... (+{git_info['dirty_overflow']} more)")
        if git_info["recent_commits"]:
            lines.append("- recent_commits: " + " ; ".join(git_info["recent_commits"][:3]))

    if brain_artifacts:
        lines.append("")
        lines.append("## BRAIN ARTIFACTS / UPLOADS / SCRATCH (POINTERS ONLY)")
        for category, items in brain_artifacts.items():
            lines.append(f"- {category}:")
            for item in items:
                lines.append(f"  - `{item['path']}` ({item['size_bytes']} B)")

    if summary.subagents:
        lines.append("")
        lines.append("## SUBAGENTS INVOKED")
        for sub in summary.subagents:
            cid = sub.conversation_id or "unknown"
            lines.append(
                f"- step {sub.step_index}: {sub.type_name} ({sub.role}) -> `conversation://{cid}`"
            )

    if mode == "digest" and summary.assistant_milestones:
        lines.append("")
        lines.append("## ASSISTANT MILESTONES (COLD DIGEST — CODE COLLAPSED)")
        for ms in summary.assistant_milestones:
            lines.append(f"### Step {ms.step_index}")
            lines.append(ms.text)

    if summary.step_blocks:
        lines.append("")
        lines.append("## TIER 2 STEP INDEX")
        for blk in summary.step_blocks:
            tools = ",".join(blk.tools_used[:5]) if blk.tools_used else "-"
            lines.append(
                f"- T{blk.turn_index} [steps {blk.start_step}-{blk.end_step}] tools=({tools}) :: {blk.user_preview}"
            )

    return "\n".join(lines)


def cmd_prepare(args: argparse.Namespace) -> int:
    app_data_dir = get_app_data_dir(args.app_data_dir)
    api = ConversationServiceClient()
    source_id = resolve_conversation_id(args.source, app_data_dir, api)
    current_id = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()

    mode = args.mode
    if mode == "auto":
        mode = "audit" if (current_id and source_id == current_id) else "digest"

    brain_dir = app_data_dir / "brain" / source_id
    if not brain_dir.exists():
        raise SystemExit(f"Error: Conversation directory not found: {brain_dir}")

    summary = parse_transcript(brain_dir, include_digest=(mode == "digest"))
    meta = _fetch_conversation_meta(api, source_id)
    git_info = None if args.no_git else probe_git(Path(args.cwd).resolve())
    brain_artifacts = probe_brain_artifacts(brain_dir)

    if args.format == "json":
        payload = {
            "source_conversation_id": source_id,
            "mode": mode,
            "meta": meta,
            "summary": summary.to_dict(),
            "git": git_info,
            "brain_artifacts": brain_artifacts,
            "brain_dir": str(brain_dir),
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    output = _format_prepare_compact(
        source_id=source_id,
        mode=mode,
        meta=meta,
        summary=summary,
        git_info=git_info,
        brain_artifacts=brain_artifacts,
        brain_dir=brain_dir,
    )
    print(output)
    return 0


def _build_mode_directive(mode: str) -> str:
    if mode == "auto":
        return (
            "[HANDOFF BOOT | MODE: AUTO]\n"
            "Adopt the handoff_packet block below as your active session state. Immediately execute "
            "`next_action` in the user's language without waiting for confirmation. Respect all "
            "`immutable_anchors` strictly. Open Tier 1/Tier 2 archive pointers ONLY if you lack a specific detail."
        )
    return (
        "[HANDOFF BOOT | MODE: STANDBY]\n"
        "Adopt the handoff_packet block below as your active session state. On this boot turn ONLY: "
        "run ZERO tools, do NOT open Tier 1/Tier 2 archive files, and do NOT start `next_action`. "
        "Reply in the user's language with 3–5 concise bullets confirming: (1) objective & current state, "
        "(2) pinned anchors/constraints count, (3) immediate next step ready — then wait for the user."
    )


def _build_archive_pointers(
    *,
    handoff_id: str,
    source_id: str,
    dossier_path: Path | None,
    forensic_path: Path,
    step_blocks: list[Any],
    lineage_ids: list[str],
) -> str:
    engine_path = str(Path(__file__).resolve())
    lines = [
        "<archive_pointers>",
        f"- Source chat: [Source conversation](conversation://{source_id})",
        f"- Handoff ID: `{handoff_id}` (lineage: `{', '.join(lineage_ids)}`)",
    ]
    if dossier_path is not None:
        lines.append(f"- Tier 1 Warm Dossier (read on demand only): `{dossier_path}`")
    lines.append(f"- Tier 2 Forensic Index: `{forensic_path}`")
    lines.append(
        f'- Tier 2 Surgical Lookup (0-bloat): `python "{engine_path}" lookup --handoff {handoff_id} --index` | `--steps START-END` | `--query "term"`'
    )
    if step_blocks:
        compact_map = " ; ".join(
            f"T{b.turn_index}[{b.start_step}-{b.end_step}]: {b.user_preview[:48]}"
            for b in step_blocks[-8:]
        )
        lines.append(f"- Recent Step Map: {compact_map}")
    lines.append("</archive_pointers>")
    return "\n".join(lines)


def _assemble_boot_packet(
    *,
    draft_text: str,
    handoff_id: str,
    source_id: str,
    chain_depth: int,
    lineage_ids: list[str],
    mode: str,
    archive_block: str,
) -> tuple[str, list[str]]:
    match = _HANDOFF_WRAPPER_RE.match(draft_text)
    inner = match.group(1).strip() if match else draft_text.strip()

    missing = [tag for tag in _REQUIRED_TAGS if f"<{tag}>" not in inner]

    if _ARCHIVE_BLOCK_RE.search(inner):
        inner = _ARCHIVE_BLOCK_RE.sub(archive_block, inner, count=1)
    else:
        inner = f"{inner}\n\n{archive_block}"

    lineage_str = ",".join(lineage_ids)
    packet = (
        f'<handoff_packet handoff_id="{handoff_id}" '
        f'source_conversation_id="{source_id}" '
        f'chain_depth="{chain_depth}" '
        f'lineage="{lineage_str}" '
        f'mode="{mode}">\n'
        f"{inner}\n"
        f"</handoff_packet>"
    )
    full_prompt = f"{_build_mode_directive(mode)}\n\n{packet}"
    return full_prompt, missing


def cmd_commit(args: argparse.Namespace) -> int:
    app_data_dir = get_app_data_dir(args.app_data_dir)
    handoffs_dir = get_handoffs_dir(app_data_dir)
    api = ConversationServiceClient()

    source_id = resolve_conversation_id(args.source, app_data_dir, api)
    brain_dir = app_data_dir / "brain" / source_id
    if not brain_dir.exists():
        raise SystemExit(f"Error: Conversation directory not found: {brain_dir}")

    boot_draft_path = Path(args.boot_file)
    if not boot_draft_path.exists():
        raise SystemExit(f"Error: Boot draft file not found: {boot_draft_path}")
    boot_raw = boot_draft_path.read_text(encoding="utf-8").strip()
    if not boot_raw:
        raise SystemExit("Error: Boot draft file is empty.")

    dossier_raw = ""
    if args.dossier_file:
        dossier_src = Path(args.dossier_file)
        if not dossier_src.exists():
            raise SystemExit(f"Error: Dossier draft file not found: {dossier_src}")
        dossier_raw = dossier_src.read_text(encoding="utf-8").strip()

    boot_clean, boot_redactions = redact_text(boot_raw)
    dossier_clean, dossier_redactions = redact_text(dossier_raw)
    total_redactions = boot_redactions + dossier_redactions

    summary = parse_transcript(brain_dir, include_digest=False)
    meta = _fetch_conversation_meta(api, source_id)
    git_info = None if args.no_git else probe_git(Path(args.cwd).resolve())
    brain_artifacts = probe_brain_artifacts(brain_dir)

    chain_depth = summary.lineage.chain_depth if summary.lineage else 1
    lineage_ids = list(summary.lineage.lineage_ids) if summary.lineage else []
    if source_id not in lineage_ids:
        lineage_ids.append(source_id)

    now_utc = datetime.now(timezone.utc)
    stamp = now_utc.strftime("%Y%m%d-%H%M%S")
    slug = sanitize_slug(args.slug or args.title or "handoff")
    handoff_id = f"{stamp}_{slug}_{source_id[:8]}"
    bundle_dir = handoffs_dir / handoff_id
    bundle_dir.mkdir(parents=True, exist_ok=True)

    dossier_out: Path | None = None
    if dossier_clean:
        dossier_out = bundle_dir / "dossier.md"
        dossier_out.write_text(dossier_clean + "\n", encoding="utf-8")

    forensic_path = bundle_dir / "forensic_index.json"
    archive_block = _build_archive_pointers(
        handoff_id=handoff_id,
        source_id=source_id,
        dossier_path=dossier_out,
        forensic_path=forensic_path,
        step_blocks=summary.step_blocks,
        lineage_ids=lineage_ids,
    )

    final_prompt, missing_tags = _assemble_boot_packet(
        draft_text=boot_clean,
        handoff_id=handoff_id,
        source_id=source_id,
        chain_depth=chain_depth,
        lineage_ids=lineage_ids,
        mode=args.mode,
        archive_block=archive_block,
    )

    boot_out = bundle_dir / "boot.md"
    boot_out.write_text(final_prompt + "\n", encoding="utf-8")

    boot_tokens = estimate_tokens(final_prompt)
    dossier_tokens = estimate_tokens(dossier_clean) if dossier_clean else 0
    reduction_pct = (
        round((1.0 - boot_tokens / summary.peak_context_tokens) * 100.0, 1)
        if summary.peak_context_tokens > 0
        else None
    )

    project_id = (
        meta.get("metadata", {}).get("projectId")
        or os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip()
        or None
    )
    environment_id = meta.get("metadata", {}).get("environmentId") or None
    title = (args.title or "").strip() or f"Handoff: {slug}"

    target_conv_id: str | None = None
    effective_model: str | None = None
    spawn_error: str | None = None
    sandbox_blocked = False
    source_tagged = False
    source_archived = False

    if not args.no_spawn:
        requested_model = (args.model or summary.last_model or "").strip() or None
        try:
            created, effective_model = api.create_conversation(
                title=title,
                prompt_text=final_prompt,
                project_id=project_id,
                environment_id=environment_id,
                model=requested_model,
                tags=["handoff"],
            )
            target_conv_id = str(created.get("conversation", {}).get("id", "")).strip() or None
        except ApiError as exc:
            spawn_error = str(exc)
            sandbox_blocked = exc.is_sandbox_blocked

    if target_conv_id and (args.tag_source or args.archive_source):
        try:
            existing_tags = list(meta.get("annotations", {}).get("tags") or [])
            annotations: dict[str, Any] = {}
            if args.tag_source:
                if "handed-off" not in existing_tags:
                    existing_tags.append("handed-off")
                annotations["tags"] = existing_tags
            if args.archive_source:
                annotations["archived"] = True
            if annotations:
                api.update_conversation(source_id, annotations)
                source_tagged = bool(args.tag_source)
                source_archived = bool(args.archive_source)
        except ApiError:
            pass

    lineage_sources = [
        {
            "conversation_id": cid,
            "brain_dir": str(app_data_dir / "brain" / cid),
        }
        for cid in lineage_ids
    ]

    forensic_payload = {
        "handoff_id": handoff_id,
        "created_at": now_utc.isoformat(),
        "title": title,
        "mode": args.mode,
        "source_conversation_id": source_id,
        "target_conversation_id": target_conv_id,
        "project_id": project_id,
        "chain_depth": chain_depth,
        "parent_handoff_id": summary.lineage.parent_handoff_id if summary.lineage else None,
        "lineage_ids": lineage_ids,
        "lineage_sources": lineage_sources,
        "brain_dir": str(brain_dir),
        "boot_file": str(boot_out),
        "dossier_file": str(dossier_out) if dossier_out else None,
        "token_stats": {
            "source_peak_tokens": summary.peak_context_tokens,
            "source_latest_tokens": summary.latest_context_tokens,
            "boot_tokens_est": boot_tokens,
            "dossier_tokens_est": dossier_tokens,
            "reduction_pct": reduction_pct,
        },
        "git_snapshot": git_info,
        "brain_artifacts": brain_artifacts,
        "subagents": [
            {
                "step_index": s.step_index,
                "type_name": s.type_name,
                "role": s.role,
                "conversation_id": s.conversation_id,
            }
            for s in summary.subagents
        ],
        "step_blocks": [
            {
                "turn_index": b.turn_index,
                "start_step": b.start_step,
                "end_step": b.end_step,
                "user_preview": b.user_preview,
                "tools_used": b.tools_used,
                "files_touched": b.files_touched,
                "assistant_step": b.assistant_step,
            }
            for b in summary.step_blocks
        ],
    }
    forensic_path.write_text(
        json.dumps(forensic_payload, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    index_entries = _load_index(handoffs_dir)
    index_entries = [e for e in index_entries if e.get("handoff_id") != handoff_id]
    index_entries.insert(
        0,
        {
            "handoff_id": handoff_id,
            "created_at": now_utc.isoformat(),
            "title": title,
            "mode": args.mode,
            "project_id": project_id,
            "source_conversation_id": source_id,
            "target_conversation_id": target_conv_id,
            "chain_depth": chain_depth,
            "boot_tokens_est": boot_tokens,
            "bundle_dir": str(bundle_dir),
        },
    )
    _save_index(handoffs_dir, index_entries)

    warnings: list[str] = []
    if missing_tags:
        warnings.append(f"Missing recommended Tier 0 sections: {', '.join(missing_tags)}")
    if boot_tokens > _BOOT_SOFT_BUDGET_TOKENS:
        warnings.append(
            f"Boot payload is ~{boot_tokens} tokens (recommended <= {_BOOT_SOFT_BUDGET_TOKENS}). "
            "Move secondary details to --dossier-file for lower recurring cost."
        )
    if sandbox_blocked:
        warnings.append(
            "ConversationService was blocked by terminal sandbox. Rerun commit outside sandbox to auto-spawn, or use portable import."
        )

    engine_path = str(Path(__file__).resolve())
    result = {
        "ok": True,
        "handoff_id": handoff_id,
        "title": title,
        "mode": args.mode,
        "chain_depth": chain_depth,
        "bundle_dir": str(bundle_dir),
        "boot_file": str(boot_out),
        "dossier_file": str(dossier_out) if dossier_out else None,
        "forensic_index": str(forensic_path),
        "source_conversation_id": source_id,
        "target_conversation_id": target_conv_id,
        "conversation_link": f"conversation://{target_conv_id}" if target_conv_id else None,
        "effective_model": effective_model,
        "source_tagged": source_tagged,
        "source_archived": source_archived,
        "spawn_error": spawn_error,
        "redactions_count": total_redactions,
        "token_stats": forensic_payload["token_stats"],
        "warnings": warnings,
        "portable_import_hint": f'/conversation-handoff import {handoff_id}',
        "lookup_cmd": f'python "{engine_path}" lookup --handoff {handoff_id} --index',
    }
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def cmd_lookup(args: argparse.Namespace) -> int:
    app_data_dir = get_app_data_dir(args.app_data_dir)
    handoffs_dir = get_handoffs_dir(app_data_dir)

    forensic: dict[str, Any] | None = None
    brain_dir: Path | None = None
    lineage_sources: list[dict[str, str]] = []

    if args.conversation:
        api = ConversationServiceClient()
        cid = resolve_conversation_id(args.conversation, app_data_dir, api)
        brain_dir = app_data_dir / "brain" / cid
        lineage_sources = [{"conversation_id": cid, "brain_dir": str(brain_dir)}]
    else:
        entry = resolve_handoff_entry(args.handoff or "latest", handoffs_dir)
        f_path = Path(entry["bundle_dir"]) / "forensic_index.json"
        if f_path.exists():
            forensic = json.loads(f_path.read_text(encoding="utf-8"))
            brain_dir = Path(forensic["brain_dir"])
            lineage_sources = list(forensic.get("lineage_sources") or [])
        if not lineage_sources:
            cid = str(entry.get("source_conversation_id", ""))
            brain_dir = app_data_dir / "brain" / cid
            lineage_sources = [{"conversation_id": cid, "brain_dir": str(brain_dir)}]

    assert brain_dir is not None

    if args.index:
        if forensic and forensic.get("step_blocks"):
            print(f"# FORENSIC STEP INDEX ({forensic['handoff_id']})")
            print(f"- source: `{forensic['source_conversation_id']}` | lineage: `{', '.join(forensic.get('lineage_ids', []))}`")
            if forensic.get("dossier_file"):
                print(f"- dossier: `{forensic['dossier_file']}`")
            for blk in forensic["step_blocks"]:
                tools = ",".join(blk.get("tools_used", [])[:5]) or "-"
                print(
                    f"- T{blk['turn_index']} [steps {blk['start_step']}-{blk['end_step']}] tools=({tools}) :: {blk['user_preview']}"
                )
            return 0
        summary = parse_transcript(brain_dir, include_digest=False)
        for blk in summary.step_blocks:
            tools = ",".join(blk.tools_used[:5]) or "-"
            print(
                f"- T{blk.turn_index} [steps {blk.start_step}-{blk.end_step}] tools=({tools}) :: {blk.user_preview}"
            )
        return 0

    if args.steps:
        raw = args.steps.strip()
        if "-" in raw:
            start_s, end_s = raw.split("-", 1)
            start_idx, end_idx = int(start_s), int(end_s)
        else:
            start_idx = end_idx = int(raw)
        target_dir = brain_dir
        if args.ancestor:
            for src in lineage_sources:
                if src["conversation_id"].startswith(args.ancestor):
                    target_dir = Path(src["brain_dir"])
                    break
        print(
            lookup_steps(
                target_dir,
                start_idx,
                end_idx,
                use_full=args.full,
                include_thinking=args.include_thinking,
                max_chars=args.max_chars,
            )
        )
        return 0

    if args.query:
        total_hits = 0
        for src in reversed(lineage_sources):
            src_dir = Path(src["brain_dir"])
            hits = search_transcript(
                src_dir,
                args.query,
                max_hits=args.max_hits,
                include_thinking=args.include_thinking,
            )
            if hits:
                print(f"## Hits in conversation `{src['conversation_id']}`")
                for h in hits:
                    print(f"- step {h['step_index']} [{h['type']}]: {h['snippet']}")
                total_hits += len(hits)
        if total_hits == 0:
            print(f"No matches for '{args.query}' across {len(lineage_sources)} conversation(s).")
        return 0

    raise SystemExit("Error: Pass one of --index, --steps START-END, or --query TERM.")


def cmd_list(args: argparse.Namespace) -> int:
    app_data_dir = get_app_data_dir(args.app_data_dir)
    handoffs_dir = get_handoffs_dir(app_data_dir)

    if args.kind == "conversations":
        api = ConversationServiceClient()
        proj = None
        if args.project == "current":
            proj = os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip() or None
        elif args.project and args.project != "all":
            proj = args.project
        try:
            convs = api.list_conversations(project_id=proj, page_size=args.limit)
        except ApiError as exc:
            raise SystemExit(f"Error listing conversations: {exc}") from exc
        if args.format == "json":
            print(json.dumps(convs, indent=2, ensure_ascii=False))
            return 0
        for c in convs:
            cid = c.get("id", "")
            title = c.get("annotations", {}).get("title") or c.get("state", {}).get("summary", "")[:70]
            updated = c.get("state", {}).get("updateTime", "")[:19]
            print(f"- `{cid}` | {updated} | {title}")
        return 0

    entries = _load_index(handoffs_dir)
    if args.project == "current":
        cur = os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip()
        if cur:
            filtered = [e for e in entries if e.get("project_id") == cur]
            if filtered:
                entries = filtered
    elif args.project and args.project != "all":
        entries = [e for e in entries if e.get("project_id") == args.project]

    entries = entries[: args.limit]
    if args.format == "json":
        print(json.dumps(entries, indent=2, ensure_ascii=False))
        return 0
    if not entries:
        print("No saved handoffs found.")
        return 0
    for e in entries:
        print(
            f"- `{e['handoff_id']}` | depth={e.get('chain_depth', 1)} | ~{e.get('boot_tokens_est', '?')} tok | {e.get('title', '')}"
        )
    return 0


def cmd_import_payload(args: argparse.Namespace) -> int:
    app_data_dir = get_app_data_dir(args.app_data_dir)
    handoffs_dir = get_handoffs_dir(app_data_dir)
    entry = resolve_handoff_entry(args.handoff or "latest", handoffs_dir)
    boot_path = Path(entry["bundle_dir"]) / "boot.md"
    if not boot_path.exists():
        raise SystemExit(f"Error: Boot payload missing at {boot_path}")
    print(boot_path.read_text(encoding="utf-8"))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="handoff_engine.py",
        description="Antigravity zero-loss, minimal-token conversation handoff engine.",
    )
    parser.add_argument("--app-data-dir", default=None, help="Override ANTIGRAVITY_APP_DATA_DIR")
    sub = parser.add_subparsers(dest="command", required=True)

    p_prep = sub.add_parser("prepare", help="Extract deterministic audit/digest manifest.")
    p_prep.add_argument("--source", default="current", help="'current', 'latest', or conversation ID/prefix")
    p_prep.add_argument("--mode", choices=["auto", "audit", "digest"], default="auto")
    p_prep.add_argument("--cwd", default=".", help="Workspace directory for adaptive git probe")
    p_prep.add_argument("--no-git", action="store_true", help="Skip git inspection")
    p_prep.add_argument("--format", choices=["compact", "json"], default="compact")
    p_prep.set_defaults(func=cmd_prepare)

    p_com = sub.add_parser("commit", help="Persist bundle, redact secrets, and spawn new chat.")
    p_com.add_argument("--boot-file", required=True, help="Path to drafted Tier 0 boot markdown")
    p_com.add_argument("--dossier-file", default=None, help="Optional path to Tier 1 warm dossier")
    p_com.add_argument("--source", default="current", help="Source conversation ID/prefix or 'current'")
    p_com.add_argument("--title", default="", help="Title for the spawned target conversation")
    p_com.add_argument("--slug", default="", help="Short kebab-case slug for handoff folder")
    p_com.add_argument("--mode", choices=["standby", "auto"], default="standby")
    p_com.add_argument("--model", default=None, help="Target model ID or tier alias (flash_lite|flash|pro)")
    p_com.add_argument("--no-spawn", action="store_true", help="Save bundle without calling CreateConversation")
    p_com.add_argument("--archive-source", action="store_true", help="Archive source conversation after handoff")
    p_com.add_argument("--no-tag-source", dest="tag_source", action="store_false", default=True)
    p_com.add_argument("--cwd", default=".", help="Workspace directory for git snapshot")
    p_com.add_argument("--no-git", action="store_true", help="Skip git snapshot")
    p_com.set_defaults(func=cmd_commit)

    p_look = sub.add_parser("lookup", help="Tier 2 surgical forensic lookup.")
    p_look.add_argument("--handoff", default=None, help="Handoff ID/prefix or 'latest'")
    p_look.add_argument("--conversation", default=None, help="Direct conversation ID/prefix")
    p_look.add_argument("--ancestor", default=None, help="Specific ancestor conversation ID prefix for --steps")
    p_look.add_argument("--index", action="store_true", help="Print compact step/turn index")
    p_look.add_argument("--steps", default=None, help="Step range: N or START-END")
    p_look.add_argument("--query", default=None, help="Case-insensitive keyword search across lineage")
    p_look.add_argument("--full", action="store_true", help="Read untruncated transcript_full.jsonl")
    p_look.add_argument("--include-thinking", action="store_true", help="Include model thinking traces")
    p_look.add_argument("--max-chars", type=int, default=6000)
    p_look.add_argument("--max-hits", type=int, default=12)
    p_look.set_defaults(func=cmd_lookup)

    p_list = sub.add_parser("list", help="List saved handoffs or conversations.")
    p_list.add_argument("--kind", choices=["handoffs", "conversations"], default="handoffs")
    p_list.add_argument("--project", default="current", help="'current', 'all', or project ID")
    p_list.add_argument("--limit", type=int, default=10)
    p_list.add_argument("--format", choices=["compact", "json"], default="compact")
    p_list.set_defaults(func=cmd_list)

    p_imp = sub.add_parser("import-payload", help="Output saved Tier 0 boot payload for manual import.")
    p_imp.add_argument("--handoff", default="latest", help="Handoff ID/prefix or 'latest'")
    p_imp.set_defaults(func=cmd_import_payload)

    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())

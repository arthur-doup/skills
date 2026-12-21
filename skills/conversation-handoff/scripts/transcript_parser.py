"""Deterministic Antigravity transcript parser, lineage detector, and forensic lookup."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from redactor import redact_text

_USER_REQUEST_RE = re.compile(r"<USER_REQUEST>\s*([\s\S]*?)\s*</USER_REQUEST>")
_UUID_RE = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)
_HANDOFF_OPEN_RE = re.compile(r"<handoff_packet\s+([^>]+)>")
_ATTR_RE = re.compile(r'(\w+)="([^"]*)"')
_ANCHORS_RE = re.compile(r"<immutable_anchors>\s*([\s\S]*?)\s*</immutable_anchors>")
_CODE_FENCE_RE = re.compile(r"```([a-zA-Z0-9_\-]*)\n([\s\S]*?)```")
_TIMESTAMP_HEADER_RE = re.compile(
    r"^(?:Created At:[^\n]*\n)?(?:Completed At:[^\n]*\n)?(?:Duration:[^\n]*\n)?",
    re.MULTILINE,
)

_MUTATION_TOOLS = {"write_file", "edit_file"}
_NOISY_TOOLS = {"update_focus", "update_steps", "read_file"}


@dataclass
class UserTurn:
    turn_index: int
    step_index: int
    created_at: str
    text: str


@dataclass
class QaPair:
    step_index: int
    questions: list[str]
    answers: str


@dataclass
class MutatedFile:
    path: str
    action: str
    step_index: int
    is_artifact: bool = False


@dataclass
class CommandRecord:
    step_index: int
    summary: str
    command_preview: str
    exit_code: int | None
    error_tail: str = ""


@dataclass
class SubagentRef:
    step_index: int
    type_name: str
    role: str
    conversation_id: str | None = None


@dataclass
class StepBlock:
    turn_index: int
    start_step: int
    end_step: int
    user_preview: str
    tools_used: list[str] = field(default_factory=list)
    files_touched: list[str] = field(default_factory=list)
    assistant_step: int | None = None


@dataclass
class ChainLineage:
    parent_handoff_id: str
    parent_conversation_id: str
    chain_depth: int
    lineage_ids: list[str]
    pinned_anchors: str


@dataclass
class AssistantMilestone:
    step_index: int
    text: str


@dataclass
class TranscriptSummary:
    total_steps: int
    last_model: str
    peak_context_tokens: int
    latest_context_tokens: int
    total_output_tokens: int
    compaction_detected: bool
    lineage: ChainLineage | None
    user_turns: list[UserTurn]
    qa_pairs: list[QaPair]
    mutated_files: list[MutatedFile]
    commands: list[CommandRecord]
    latest_checklist: list[dict[str, str]]
    subagents: list[SubagentRef]
    step_blocks: list[StepBlock]
    assistant_milestones: list[AssistantMilestone] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def decode_tool_arg(value: Any) -> Any:
    """Decode Antigravity transcript tool_call args (often JSON-encoded strings)."""
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped:
        return value
    if (stripped[0] == '"' and stripped[-1] == '"') or stripped[0] in "[{":
        try:
            return json.loads(stripped)
        except json.JSONDecodeError:
            return value
    return value


def strip_user_boilerplate(raw: str) -> str:
    """Extract pure user text from Antigravity USER_INPUT wrapper tags."""
    if not raw:
        return ""
    match = _USER_REQUEST_RE.search(raw)
    text = match.group(1) if match else raw
    return text.strip()


def _strip_step_timestamps(content: str) -> str:
    return _TIMESTAMP_HEADER_RE.sub("", content, count=1).strip()


def extract_chain_lineage(first_user_text: str) -> ChainLineage | None:
    """Detect whether this conversation booted from a previous handoff packet."""
    open_match = _HANDOFF_OPEN_RE.search(first_user_text)
    if not open_match:
        return None

    attrs = dict(_ATTR_RE.findall(open_match.group(1)))
    parent_handoff_id = attrs.get("handoff_id", "").strip()
    parent_conv_id = attrs.get("source_conversation_id", "").strip()
    try:
        prev_depth = int(attrs.get("chain_depth", "1"))
    except ValueError:
        prev_depth = 1

    raw_lineage = attrs.get("lineage", "").strip()
    lineage_ids = [item.strip() for item in raw_lineage.split(",") if item.strip()]
    if parent_conv_id and parent_conv_id not in lineage_ids:
        lineage_ids.append(parent_conv_id)

    anchors_match = _ANCHORS_RE.search(first_user_text)
    pinned_anchors = anchors_match.group(1).strip() if anchors_match else ""

    return ChainLineage(
        parent_handoff_id=parent_handoff_id,
        parent_conversation_id=parent_conv_id,
        chain_depth=prev_depth + 1,
        lineage_ids=lineage_ids,
        pinned_anchors=pinned_anchors,
    )


def _iter_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.exists():
        return rows
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def load_full_steps(full_path: Path, needed_indices: set[int]) -> dict[int, dict[str, Any]]:
    """Stream transcript_full.jsonl and return only requested step_index records."""
    if not needed_indices or not full_path.exists():
        return {}
    found: dict[int, dict[str, Any]] = {}
    with full_path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            idx = row.get("step_index")
            if idx in needed_indices:
                found[idx] = row
                if len(found) == len(needed_indices):
                    break
    return found


def _compress_milestone(text: str, step_index: int, max_chars: int = 900) -> str:
    def _collapse_fence(match: re.Match[str]) -> str:
        lang = match.group(1) or "text"
        body = match.group(2)
        lines = body.splitlines()
        if len(lines) <= 10:
            return match.group(0)
        return f"[code:{lang}, {len(lines)} lines — lookup --steps {step_index}-{step_index}]"

    cleaned = _CODE_FENCE_RE.sub(_collapse_fence, text.strip())
    if len(cleaned) > max_chars:
        half = max_chars // 2 - 40
        cleaned = (
            f"{cleaned[:half]}\n... [truncated — lookup --steps {step_index}-{step_index}] ...\n"
            f"{cleaned[-half:]}"
        )
    return cleaned


def _pair_tool_results(
    rows: list[dict[str, Any]], planner_pos: int, tool_calls: list[dict[str, Any]]
) -> list[tuple[dict[str, Any], dict[str, Any] | None]]:
    """Pair a PLANNER_RESPONSE's tool_calls 1-to-1 with subsequent GENERIC steps."""
    paired: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
    cursor = planner_pos + 1
    generic_steps: list[dict[str, Any]] = []
    while cursor < len(rows) and len(generic_steps) < len(tool_calls):
        candidate = rows[cursor]
        if candidate.get("type") in {"USER_INPUT", "PLANNER_RESPONSE"}:
            break
        if candidate.get("type") == "GENERIC":
            generic_steps.append(candidate)
        cursor += 1

    for idx, call in enumerate(tool_calls):
        result_step = generic_steps[idx] if idx < len(generic_steps) else None
        paired.append((call, result_step))
    return paired


def _extract_error_tail(content: str, max_chars: int = 240) -> str:
    clean = _strip_step_timestamps(content)
    lines = [ln.strip() for ln in clean.splitlines() if ln.strip()]
    tail = " | ".join(lines[-4:])
    if len(tail) > max_chars:
        return tail[-max_chars:]
    return tail


def _collect_truncation_needs(
    rows: list[dict[str, Any]], include_digest: bool
) -> set[int]:
    needed: set[int] = set()
    for pos, row in enumerate(rows):
        step_type = row.get("type")
        truncated = row.get("truncated_fields") or []
        if step_type == "USER_INPUT" and "content" in truncated:
            needed.add(row["step_index"])
        elif step_type == "PLANNER_RESPONSE":
            if include_digest and "content" in truncated and row.get("content"):
                needed.add(row["step_index"])
            calls = row.get("tool_calls") or []
            if truncated and any(
                c.get("name") in {"ask_question", "update_steps"} for c in calls
            ):
                needed.add(row["step_index"])
            for call, res in _pair_tool_results(rows, pos, calls):
                if call.get("name") == "ask_question" and res is not None:
                    if "content" in (res.get("truncated_fields") or []):
                        needed.add(res["step_index"])
    return needed


def parse_transcript(brain_dir: Path, include_digest: bool = False) -> TranscriptSummary:
    """Deterministically parse transcript.jsonl (+ targeted full recovery) into structured signal."""
    logs_dir = brain_dir / ".system_generated" / "logs"
    compact_path = logs_dir / "transcript.jsonl"
    full_path = logs_dir / "transcript_full.jsonl"

    rows = _iter_jsonl(compact_path)
    if not rows:
        return TranscriptSummary(
            total_steps=0,
            last_model="",
            peak_context_tokens=0,
            latest_context_tokens=0,
            total_output_tokens=0,
            compaction_detected=False,
            lineage=None,
            user_turns=[],
            qa_pairs=[],
            mutated_files=[],
            commands=[],
            latest_checklist=[],
            subagents=[],
            step_blocks=[],
        )

    needed_full = _collect_truncation_needs(rows, include_digest)
    full_map = load_full_steps(full_path, needed_full)

    user_turns: list[UserTurn] = []
    qa_pairs: list[QaPair] = []
    mutated_by_path: dict[str, MutatedFile] = {}
    commands: list[CommandRecord] = []
    latest_checklist: list[dict[str, str]] = []
    subagents: list[SubagentRef] = []
    step_blocks: list[StepBlock] = []
    assistant_milestones: list[AssistantMilestone] = []

    last_model = ""
    peak_ctx = 0
    latest_ctx = 0
    prev_ctx = 0
    total_out = 0
    compaction_detected = False
    lineage: ChainLineage | None = None
    current_block: StepBlock | None = None

    for pos, row in enumerate(rows):
        step_idx = int(row.get("step_index", pos))
        step_type = row.get("type", "")
        full_row = full_map.get(step_idx, row)

        if step_type == "USER_INPUT":
            raw_text = strip_user_boilerplate(str(full_row.get("content", "")))
            if not user_turns:
                lineage = extract_chain_lineage(raw_text)
            turn_num = len(user_turns) + 1
            safe_text, _ = redact_text(raw_text)
            user_turns.append(
                UserTurn(
                    turn_index=turn_num,
                    step_index=step_idx,
                    created_at=str(row.get("created_at", "")),
                    text=safe_text,
                )
            )
            preview = " ".join(safe_text.split())[:140]
            current_block = StepBlock(
                turn_index=turn_num,
                start_step=step_idx,
                end_step=step_idx,
                user_preview=preview,
            )
            step_blocks.append(current_block)
            continue

        if current_block is not None:
            current_block.end_step = step_idx

        if step_type != "PLANNER_RESPONSE":
            continue

        if row.get("model"):
            last_model = str(row["model"])
        ctx_tokens = int(row.get("input_tokens") or 0) + int(
            row.get("cache_read_tokens") or 0
        )
        if ctx_tokens > 0:
            if prev_ctx >= 30_000 and ctx_tokens < int(prev_ctx * 0.65):
                compaction_detected = True
            prev_ctx = ctx_tokens
            latest_ctx = ctx_tokens
            peak_ctx = max(peak_ctx, ctx_tokens)
        total_out += int(row.get("output_tokens") or 0)

        visible_reply = str(full_row.get("content", "") or "").strip()
        if visible_reply:
            if current_block is not None:
                current_block.assistant_step = step_idx
            if include_digest:
                safe_reply, _ = redact_text(visible_reply)
                assistant_milestones.append(
                    AssistantMilestone(
                        step_index=step_idx,
                        text=_compress_milestone(safe_reply, step_idx),
                    )
                )

        tool_calls = full_row.get("tool_calls") or row.get("tool_calls") or []
        for call, res in _pair_tool_results(rows, pos, tool_calls):
            name = str(call.get("name", ""))
            raw_args = call.get("args") or {}
            args = {k: decode_tool_arg(v) for k, v in raw_args.items()}

            if current_block is not None and name and name not in _NOISY_TOOLS:
                if name not in current_block.tools_used:
                    current_block.tools_used.append(name)

            if name in _MUTATION_TOOLS:
                file_path = str(args.get("Path", "")).strip()
                if file_path:
                    is_artifact = bool(args.get("ArtifactMetadata"))
                    mutated_by_path[file_path] = MutatedFile(
                        path=file_path,
                        action=name,
                        step_index=step_idx,
                        is_artifact=is_artifact,
                    )
                    if current_block is not None and file_path not in current_block.files_touched:
                        current_block.files_touched.append(file_path)

            elif name == "update_steps":
                steps = args.get("steps")
                if isinstance(steps, list):
                    latest_checklist = [
                        {
                            "title": str(item.get("title", "")),
                            "status": str(item.get("status", "")),
                        }
                        for item in steps
                        if isinstance(item, dict)
                    ]

            elif name == "ask_question" and res is not None:
                res_full = full_map.get(res.get("step_index", -1), res)
                q_list: list[str] = []
                raw_qs = args.get("questions")
                if isinstance(raw_qs, list):
                    q_list = [
                        str(q.get("question", ""))
                        for q in raw_qs
                        if isinstance(q, dict) and q.get("question")
                    ]
                ans_text = _strip_step_timestamps(str(res_full.get("content", "")))
                safe_ans, _ = redact_text(ans_text)
                qa_pairs.append(
                    QaPair(
                        step_index=int(res.get("step_index", step_idx)),
                        questions=q_list,
                        answers=safe_ans,
                    )
                )

            elif name == "run_command":
                cmd_line = str(args.get("CommandLine", "")).strip()
                if "handoff_engine.py" in cmd_line:
                    continue
                summary = str(args.get("toolSummary", "")).strip() or cmd_line[:60]
                safe_cmd, _ = redact_text(" ".join(cmd_line.split())[:140])
                exit_code = res.get("exit_code") if res is not None else None
                err_tail = ""
                if res is not None and exit_code not in (None, 0):
                    raw_tail = _extract_error_tail(str(res.get("content", "")))
                    err_tail, _ = redact_text(raw_tail)
                commands.append(
                    CommandRecord(
                        step_index=int(res["step_index"]) if res is not None else step_idx,
                        summary=summary,
                        command_preview=safe_cmd,
                        exit_code=exit_code,
                        error_tail=err_tail,
                    )
                )

            elif name == "invoke_subagent":
                sub_conv_id: str | None = None
                if res is not None:
                    res_text = str(res.get("content", ""))
                    uuid_match = _UUID_RE.search(res_text)
                    if uuid_match:
                        sub_conv_id = uuid_match.group(0)
                subagents.append(
                    SubagentRef(
                        step_index=step_idx,
                        type_name=str(args.get("TypeName", "")),
                        role=str(args.get("Role", "")),
                        conversation_id=sub_conv_id,
                    )
                )

    return TranscriptSummary(
        total_steps=len(rows),
        last_model=last_model,
        peak_context_tokens=peak_ctx,
        latest_context_tokens=latest_ctx,
        total_output_tokens=total_out,
        compaction_detected=compaction_detected,
        lineage=lineage,
        user_turns=user_turns,
        qa_pairs=qa_pairs,
        mutated_files=list(mutated_by_path.values()),
        commands=commands[-15:],
        latest_checklist=latest_checklist,
        subagents=subagents,
        step_blocks=step_blocks,
        assistant_milestones=assistant_milestones,
    )


def lookup_steps(
    brain_dir: Path,
    start_step: int,
    end_step: int,
    use_full: bool = False,
    include_thinking: bool = False,
    max_chars: int = 6000,
) -> str:
    """Retrieve exact step range from transcript(.jsonl|_full.jsonl) with hard char cap."""
    logs_dir = brain_dir / ".system_generated" / "logs"
    target = logs_dir / ("transcript_full.jsonl" if use_full else "transcript.jsonl")
    if not target.exists():
        target = logs_dir / "transcript.jsonl"
    if not target.exists():
        return f"Transcript not found in {logs_dir}"

    chunks: list[str] = []
    consumed = 0

    with target.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            idx = int(row.get("step_index", -1))
            if idx < start_step:
                continue
            if idx > end_step:
                break

            parts: list[str] = [
                f"--- STEP {idx} [{row.get('type', '?')} | {row.get('source', '?')}] ---"
            ]
            if row.get("exit_code") is not None:
                parts.append(f"exit_code: {row['exit_code']}")
            if row.get("tool_calls"):
                names = [str(tc.get("name", "")) for tc in row["tool_calls"]]
                parts.append(f"tool_calls: {', '.join(names)}")
            if include_thinking and row.get("thinking"):
                parts.append(f"[thinking]\n{row['thinking']}")
            content = str(row.get("content", "") or "")
            if row.get("type") == "USER_INPUT":
                content = strip_user_boilerplate(content)
            else:
                content = _strip_step_timestamps(content)
            if content:
                safe_content, _ = redact_text(content)
                parts.append(safe_content)

            block = "\n".join(parts)
            remaining = max_chars - consumed
            if remaining <= 0:
                chunks.append(
                    f"\n[OUTPUT CAPPED AT {max_chars} CHARS — narrow --steps range or raise --max-chars]"
                )
                break
            if len(block) > remaining:
                chunks.append(block[:remaining] + "\n...[step truncated by --max-chars]")
                consumed = max_chars
                break
            chunks.append(block)
            consumed += len(block)

    return "\n\n".join(chunks) if chunks else f"No steps found in range {start_step}-{end_step}."


def search_transcript(
    brain_dir: Path,
    query: str,
    max_hits: int = 12,
    include_thinking: bool = False,
) -> list[dict[str, Any]]:
    """Search transcript_full.jsonl (fallback to transcript.jsonl) for lossless matches."""
    logs_dir = brain_dir / ".system_generated" / "logs"
    target = logs_dir / "transcript_full.jsonl"
    if not target.exists():
        target = logs_dir / "transcript.jsonl"
    if not target.exists():
        return []

    needle = query.lower().strip()
    if not needle:
        return []

    hits: list[dict[str, Any]] = []
    with target.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            step_idx = int(row.get("step_index", -1))
            haystack_parts = [str(row.get("content", "") or "")]
            if include_thinking and row.get("thinking"):
                haystack_parts.append(str(row["thinking"]))
            if row.get("tool_calls"):
                haystack_parts.append(json.dumps(row["tool_calls"], ensure_ascii=False))
            haystack = "\n".join(haystack_parts)
            pos = haystack.lower().find(needle)
            if pos == -1:
                continue
            start = max(0, pos - 90)
            end = min(len(haystack), pos + len(needle) + 150)
            snippet = " ".join(haystack[start:end].split())
            safe_snippet, _ = redact_text(snippet)
            hits.append(
                {
                    "step_index": step_idx,
                    "type": row.get("type", ""),
                    "snippet": safe_snippet,
                }
            )
            if len(hits) >= max_hits:
                break
    return hits

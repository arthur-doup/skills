"""Automated test suite for the conversation-handoff skill engine."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

import antigravity_api  # noqa: E402
import handoff_engine  # noqa: E402
import redactor  # noqa: E402
import transcript_parser  # noqa: E402


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def _make_sample_conversation(
    app_data: Path,
    conv_id: str,
    first_user_msg: str,
    extra_user_msg: str | None = None,
) -> Path:
    brain = app_data / "brain" / conv_id
    logs = brain / ".system_generated" / "logs"

    long_code = "\n".join(f"line_{i} = {i}" for i in range(25))
    compact_rows = [
        {
            "step_index": 0,
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "status": "DONE",
            "created_at": "2026-12-21T10:00:00Z",
            "content": f"<USER_REQUEST>\n{first_user_msg[:40]}...\n</USER_REQUEST>",
            "truncated_fields": ["content"],
        },
        {
            "step_index": 1,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "status": "DONE",
            "model": "gemini-4-neon-xhigh",
            "input_tokens": 20000,
            "cache_read_tokens": 40000,
            "output_tokens": 800,
            "thinking": "SUPER SECRET INTERNAL THINKING SHOULD NEVER LEAK",
            "content": f"Decisão arquitetural concluída.\n```python\n{long_code}\n```",
            "tool_calls": [
                {
                    "name": "ask_question",
                    "args": {
                        "questions": json.dumps(
                            [{"question": "Qual banco usar?"}], ensure_ascii=False
                        )
                    },
                },
                {
                    "name": "edit_file",
                    "args": {"Path": json.dumps("src/auth/token.ts")},
                },
                {
                    "name": "run_command",
                    "args": {
                        "CommandLine": json.dumps("npm test"),
                        "toolSummary": json.dumps("Run unit tests"),
                    },
                },
                {
                    "name": "update_steps",
                    "args": {
                        "steps": json.dumps(
                            [
                                {"title": "Fix auth", "status": "done"},
                                {"title": "Deploy", "status": "in_progress"},
                            ]
                        )
                    },
                },
                {
                    "name": "invoke_subagent",
                    "args": {
                        "TypeName": json.dumps("research"),
                        "Role": json.dumps("Auth Auditor"),
                    },
                },
            ],
        },
        {
            "step_index": 2,
            "source": "MODEL",
            "type": "GENERIC",
            "status": "DONE",
            "content": "Created At: x\nCompleted At: y\nDuration: 5s\nA1: PostgreSQL com Prisma (não usar MongoDB)",
        },
        {
            "step_index": 3,
            "source": "MODEL",
            "type": "GENERIC",
            "status": "DONE",
            "content": "Edited successfully",
        },
        {
            "step_index": 4,
            "source": "MODEL",
            "type": "GENERIC",
            "status": "DONE",
            "exit_code": 1,
            "content": "Created At: x\nCommand exited with code 1.\nError: ECONNREFUSED 127.0.0.1:5432",
        },
        {
            "step_index": 5,
            "source": "MODEL",
            "type": "GENERIC",
            "status": "DONE",
            "content": "OK",
        },
        {
            "step_index": 6,
            "source": "MODEL",
            "type": "GENERIC",
            "status": "DONE",
            "content": "Subagent started with conversationId: 11111111-2222-3333-4444-555555555555",
        },
        {
            "step_index": 7,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "status": "DONE",
            "model": "gemini-4-neon-xhigh",
            "input_tokens": 5000,
            "cache_read_tokens": 10000,
            "output_tokens": 300,
            "content": "Compaction occurred and we kept going.",
        },
    ]

    full_rows = [dict(r) for r in compact_rows]
    full_rows[0]["content"] = (
        f"<USER_REQUEST>\n{first_user_msg}\n</USER_REQUEST>\n"
        "<ADDITIONAL_METADATA>ignored</ADDITIONAL_METADATA>"
    )
    full_rows[0].pop("truncated_fields", None)

    if extra_user_msg:
        turn2 = {
            "step_index": 8,
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "status": "DONE",
            "created_at": "2026-12-21T10:15:00Z",
            "content": f"<USER_REQUEST>\n{extra_user_msg}\n</USER_REQUEST>",
        }
        compact_rows.append(turn2)
        full_rows.append(turn2)

    _write_jsonl(logs / "transcript.jsonl", compact_rows)
    _write_jsonl(logs / "transcript_full.jsonl", full_rows)

    (brain / "implementation_plan.md").write_text("# Plan\n", encoding="utf-8")
    (brain / ".user_uploaded").mkdir(parents=True, exist_ok=True)
    (brain / ".user_uploaded" / "mockup.png").write_bytes(b"PNG")
    return brain


class RedactorTests(unittest.TestCase):
    def test_redacts_secrets_and_preserves_uuids_and_paths(self) -> None:
        sample = (
            "Conversation: dc486b84-afad-491c-ba3f-228c008c6e3d\n"
            "Path: C:\\Users\\ARTHUR\\project\\.env\n"
            "OPENAI_API_KEY=sk-proj-abcdefghijklmnopqrstuvwxyz123456\n"
            "GITHUB_TOKEN=ghp_1234567890abcdefghijklmnopqrstuvwxyz\n"
            "GOOGLE=AIzaSyDummyKeyValue1234567890abcdefghijk\n"
            "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTYifQ.signature1234567890\n"
            "DB=postgres://admin:SuperSecretPass99@db.example.com:5432/app\n"
            "SAFE_PLACEHOLDER_TOKEN=<SET>\n"
            "CUSTOM_SECRET=my_very_real_secret_value_987654\n"
        )
        cleaned, count = redactor.redact_text(sample)
        self.assertGreaterEqual(count, 6)
        self.assertIn("dc486b84-afad-491c-ba3f-228c008c6e3d", cleaned)
        self.assertIn("C:\\Users\\ARTHUR\\project\\.env", cleaned)
        self.assertIn("SAFE_PLACEHOLDER_TOKEN=<SET>", cleaned)
        self.assertIn("OPENAI_API_KEY=", cleaned)
        self.assertNotIn("SuperSecretPass99", cleaned)
        self.assertNotIn("my_very_real_secret_value_987654", cleaned)
        self.assertNotIn("ghp_1234567890", cleaned)


class ParserTests(unittest.TestCase):
    def test_full_recovery_pairing_compaction_and_digest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_data = Path(tmp)
            cid = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
            full_prompt = (
                "Precisamos migrar o módulo de autenticação OAuth com chave única "
                "TOKEN_ANCHOR_XYZ_999 sem quebrar webhooks."
            )
            brain = _make_sample_conversation(app_data, cid, full_prompt)

            summary = transcript_parser.parse_transcript(brain, include_digest=True)
            self.assertEqual(summary.last_model, "gemini-4-neon-xhigh")
            self.assertTrue(summary.compaction_detected)
            self.assertEqual(summary.peak_context_tokens, 60000)
            self.assertIn("TOKEN_ANCHOR_XYZ_999", summary.user_turns[0].text)
            self.assertNotIn("ADDITIONAL_METADATA", summary.user_turns[0].text)
            self.assertEqual(len(summary.qa_pairs), 1)
            self.assertIn("PostgreSQL", summary.qa_pairs[0].answers)
            self.assertEqual(summary.mutated_files[0].path, "src/auth/token.ts")
            self.assertEqual(summary.commands[0].exit_code, 1)
            self.assertIn("ECONNREFUSED", summary.commands[0].error_tail)
            self.assertEqual(summary.latest_checklist[1]["status"], "in_progress")
            self.assertEqual(
                summary.subagents[0].conversation_id,
                "11111111-2222-3333-4444-555555555555",
            )
            self.assertEqual(len(summary.assistant_milestones), 2)
            self.assertIn("[code:python, 25 lines", summary.assistant_milestones[0].text)
            self.assertNotIn("SUPER SECRET INTERNAL THINKING", summary.assistant_milestones[0].text)


class EngineEndToEndTests(unittest.TestCase):
    def test_multi_hop_handoff_and_forensic_lineage_lookup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_data = Path(tmp)
            chat_a = "aaaaaaaa-1111-2222-3333-444444444444"
            chat_b = "bbbbbbbb-1111-2222-3333-444444444444"
            _make_sample_conversation(
                app_data,
                chat_a,
                "Regra imutável da sessão A: usar arquitetura hexagonal e palavra-chave FALCON_77.",
            )

            boot_draft_a = app_data / "draft_a.md"
            boot_draft_a.write_text(
                "<goal_and_status>\n- Objective: Migrar OAuth\n- Language: pt-BR\n- State: Em andamento\n</goal_and_status>\n"
                "<immutable_anchors>\n- Regra: Nunca usar MongoDB; sempre PostgreSQL.\n- Dead End: Redis pubsub falhou com timeout.\n</immutable_anchors>\n"
                "<decisions_and_rationale>\n- Prisma escolhido -> tipagem forte.\n</decisions_and_rationale>\n"
                "<ground_truth>\n- File: `src/auth/token.ts`\n- Secret leak test: sk-ant-abcdefghijklmnopqrstuvwxyz123456\n</ground_truth>\n"
                "<open_threads>\n- Revisar retry de webhook.\n</open_threads>\n"
                "<next_action>\n- Corrigir conexão 5432 e rodar npm test.\n</next_action>\n",
                encoding="utf-8",
            )
            dossier_a = app_data / "dossier_a.md"
            dossier_a.write_text("# Dossier A\nDetalhes extras de OAuth.\n", encoding="utf-8")

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = handoff_engine.main(
                    [
                        "--app-data-dir",
                        str(app_data),
                        "commit",
                        "--source",
                        chat_a,
                        "--boot-file",
                        str(boot_draft_a),
                        "--dossier-file",
                        str(dossier_a),
                        "--title",
                        "Handoff: OAuth",
                        "--slug",
                        "oauth-mig",
                        "--mode",
                        "standby",
                        "--no-spawn",
                        "--no-git",
                    ]
                )
            self.assertEqual(rc, 0)
            res_a = json.loads(buf.getvalue())
            self.assertEqual(res_a["redactions_count"], 1)
            self.assertEqual(res_a["chain_depth"], 1)
            boot_a_text = Path(res_a["boot_file"]).read_text(encoding="utf-8")
            self.assertIn("[HANDOFF BOOT | MODE: STANDBY]", boot_a_text)
            self.assertIn("[REDACTED:ANTHROPIC_KEY]", boot_a_text)
            self.assertIn("<archive_pointers>", boot_a_text)

            # Simulate Chat B starting from Chat A's boot payload, then doing a second handoff!
            _make_sample_conversation(
                app_data,
                chat_b,
                boot_a_text,
                extra_user_msg="Agora implemente também o rate limit no endpoint /login.",
            )

            prep_buf = io.StringIO()
            with redirect_stdout(prep_buf):
                rc = handoff_engine.main(
                    [
                        "--app-data-dir",
                        str(app_data),
                        "prepare",
                        "--source",
                        chat_b,
                        "--mode",
                        "audit",
                        "--no-git",
                    ]
                )
            self.assertEqual(rc, 0)
            prep_out = prep_buf.getvalue()
            self.assertIn("PRIOR HANDOFF LINEAGE", prep_out)
            self.assertIn("next_chain_depth: 2", prep_out)
            self.assertIn("Nunca usar MongoDB", prep_out)

            # Commit Handoff 2 from Chat B (auto mode)
            boot_draft_b = app_data / "draft_b.md"
            boot_draft_b.write_text(
                boot_draft_a.read_text(encoding="utf-8").replace(
                    "sk-ant-abcdefghijklmnopqrstuvwxyz123456", "clean"
                ),
                encoding="utf-8",
            )
            buf_b = io.StringIO()
            with redirect_stdout(buf_b):
                rc = handoff_engine.main(
                    [
                        "--app-data-dir",
                        str(app_data),
                        "commit",
                        "--source",
                        chat_b,
                        "--boot-file",
                        str(boot_draft_b),
                        "--title",
                        "Handoff: OAuth + Rate Limit",
                        "--slug",
                        "oauth-rate",
                        "--mode",
                        "auto",
                        "--no-spawn",
                        "--no-git",
                    ]
                )
            self.assertEqual(rc, 0)
            res_b = json.loads(buf_b.getvalue())
            self.assertEqual(res_b["chain_depth"], 2)
            forensic_b = json.loads(Path(res_b["forensic_index"]).read_text(encoding="utf-8"))
            self.assertEqual(forensic_b["parent_handoff_id"], res_a["handoff_id"])
            self.assertEqual(forensic_b["lineage_ids"], [chat_a, chat_b])
            boot_b_text = Path(res_b["boot_file"]).read_text(encoding="utf-8")
            self.assertIn("[HANDOFF BOOT | MODE: AUTO]", boot_b_text)

            # Forensic multi-hop search from Handoff 2 must find FALCON_77 in Chat A!
            look_buf = io.StringIO()
            with redirect_stdout(look_buf):
                rc = handoff_engine.main(
                    [
                        "--app-data-dir",
                        str(app_data),
                        "lookup",
                        "--handoff",
                        res_b["handoff_id"],
                        "--query",
                        "FALCON_77",
                    ]
                )
            self.assertEqual(rc, 0)
            look_out = look_buf.getvalue()
            self.assertIn(chat_a, look_out)
            self.assertIn("FALCON_77", look_out)

            # Test import-payload & list
            imp_buf = io.StringIO()
            with redirect_stdout(imp_buf):
                rc = handoff_engine.main(
                    [
                        "--app-data-dir",
                        str(app_data),
                        "import-payload",
                        "--handoff",
                        "latest",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertIn(res_b["handoff_id"], imp_buf.getvalue())


class ApiFallbackTests(unittest.TestCase):
    def test_model_to_tier_and_http400_fallback(self) -> None:
        self.assertEqual(antigravity_api.model_to_tier("gemini-4-neon-xhigh"), "pro")
        self.assertEqual(antigravity_api.model_to_tier("gemini-4-hydrogen"), "flash")
        self.assertEqual(antigravity_api.model_to_tier("flash_lite"), "flash_lite")

        client = antigravity_api.ConversationServiceClient(
            address="localhost:9999", csrf_token="tok"
        )
        calls: list[dict] = []

        def fake_post(method: str, payload: dict) -> dict:
            calls.append(payload)
            if payload.get("model") == "gemini-4-neon-xhigh":
                raise antigravity_api.ApiError("invalid model", status=400)
            return {"conversation": {"id": "new-id-123"}}

        with mock.patch.object(client, "_post", side_effect=fake_post):
            resp, eff = client.create_conversation(
                title="Test",
                prompt_text="Hello",
                model="gemini-4-neon-xhigh",
            )
        self.assertEqual(eff, "pro")
        self.assertEqual(resp["conversation"]["id"], "new-id-123")
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)

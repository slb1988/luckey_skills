import gzip
import io
import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from memory_hook import (
    Config,
    HubClient,
    HubError,
    StateStore,
    UNCONFIGURED_USER_ID,
    UserProfile,
    build_parser,
    build_snapshot,
    classify_snapshot,
    command_capture,
    command_configure,
    command_persona_card,
    command_recall,
    command_search,
    extract_referenced_project_ids,
    flush_pending,
    format_context,
    format_context_with_count,
    format_recall_context,
    head_tail_sample,
    heuristic_meaningful,
    is_noise_user_text,
    load_session_texts,
    pi_memory_draft_path,
    project_id_for_cwd,
    read_hook_input,
    request_user_profile,
    save_client_profile,
    session_user_texts,
    setup_reminder,
    strip_skill_wrapper,
    transcript_tail_interrupted,
    write_recall_result_file,
)


class MemoryHookTest(unittest.TestCase):
    @staticmethod
    def profile(user_id="user-a", display_name="User A"):
        return UserProfile(user_id, display_name, "Long-lived test user")

    @staticmethod
    def config(directory):
        return Config(
            hub_url="http://memory.test",
            default_user_id="user-a",
            agent_id="test-agent",
            archive_project_id="agent-history",
            api_key=None,
            timeout_seconds=8,
            state_dir=Path(directory),
        )

    def test_persona_card_resolves_unique_active_self_and_returns_canonical_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            client = HubClient(self.config(directory))
            calls = []
            canonical = {
                "renderer_version": "persona-card/1",
                "person_id": "self-active",
                "markdown": "# 关于 User A\n\n## 稳定特性\n- 简洁直接",
                "budget": {"max_chars": 2000},
            }

            def fake_request(method, path, project_id, user_id, **_kwargs):
                calls.append((method, path, project_id, user_id))
                if path == "/v1/persons":
                    return {
                        "persons": [
                            {"person_id": "child", "kind": "child", "status": "active"},
                            {"person_id": "self-old", "kind": "self", "status": "archived"},
                            {"person_id": "self-active", "kind": "self", "status": "active"},
                        ]
                    }
                return canonical

            client.request = fake_request
            self.assertIs(client.persona_card("project-a", "user-a"), canonical)
            self.assertEqual(
                [call[1] for call in calls],
                ["/v1/persons", "/v1/persons/self-active/card"],
            )

    def test_persona_card_explicit_id_skips_discovery_and_url_encodes(self):
        with tempfile.TemporaryDirectory() as directory:
            client = HubClient(self.config(directory))
            paths = []

            def fake_request(_method, path, _project_id, _user_id, **_kwargs):
                paths.append(path)
                return {
                    "renderer_version": "persona-card/1",
                    "person_id": "person/a",
                    "markdown": "# canonical",
                }

            client.request = fake_request
            card = client.persona_card("project-a", "user-a", "person/a")
            self.assertEqual(card["markdown"], "# canonical")
            self.assertEqual(paths, ["/v1/persons/person%2Fa/card"])

    def test_persona_card_discovery_and_payload_fail_closed(self):
        cases = (
            ({"persons": []}, "PERSON_NOT_FOUND"),
            (
                {
                    "persons": [
                        {"person_id": "a", "kind": "self", "status": "active"},
                        {"person_id": "b", "kind": "self", "status": "active"},
                    ]
                },
                "MULTIPLE_ACTIVE_SELF",
            ),
            ({"persons": "bad"}, "BAD_RESPONSE"),
        )
        for listed, code in cases:
            with self.subTest(code=code), tempfile.TemporaryDirectory() as directory:
                client = HubClient(self.config(directory))
                client.request = lambda *_args, **_kwargs: listed
                with self.assertRaises(HubError) as failure:
                    client.persona_card("project-a", "user-a")
                self.assertEqual(failure.exception.error_code, code)

        with tempfile.TemporaryDirectory() as directory:
            client = HubClient(self.config(directory))
            client.request = lambda *_args, **_kwargs: {
                "renderer_version": "persona-card/1",
                "person_id": "different",
                "markdown": "# canonical",
            }
            with self.assertRaises(HubError) as bad_card:
                client.persona_card("project-a", "user-a", "expected")
            self.assertEqual(bad_card.exception.error_code, "BAD_RESPONSE")

    def test_persona_card_command_markdown_json_and_stable_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            config = self.config(directory)
            canonical = {
                "renderer_version": "persona-card/1",
                "person_id": "self-active",
                "markdown": "# canonical persona",
                "budget": {"max_chars": 2000},
            }
            base_args = dict(
                person_id=None,
                source="pi",
                user_id=None,
                display_name=None,
                summary=None,
                project="project-a",
                json=False,
            )
            with patch("memory_hook.request_user_profile", return_value=self.profile()), patch.object(
                HubClient, "persona_card", return_value=canonical
            ):
                stdout = io.StringIO()
                with patch("sys.stdout", stdout):
                    self.assertEqual(
                        command_persona_card(SimpleNamespace(**base_args), config), 0
                    )
                self.assertEqual(stdout.getvalue(), "# canonical persona\n")
                stdout = io.StringIO()
                with patch("sys.stdout", stdout):
                    self.assertEqual(
                        command_persona_card(
                            SimpleNamespace(**{**base_args, "json": True}), config
                        ),
                        0,
                    )
                self.assertEqual(json.loads(stdout.getvalue()), canonical)

            failures = (
                (HubError("HTTP 401", status_code=401), "UNAUTHENTICATED"),
                (HubError("HTTP 404", status_code=404), "PERSON_NOT_FOUND"),
                (HubError("many", error_code="MULTIPLE_ACTIVE_SELF"), "MULTIPLE_ACTIVE_SELF"),
                (HubError("bad", error_code="BAD_RESPONSE"), "BAD_RESPONSE"),
            )
            for error, code in failures:
                with self.subTest(code=code), patch(
                    "memory_hook.request_user_profile", return_value=self.profile()
                ), patch.object(HubClient, "persona_card", side_effect=error):
                    stdout = io.StringIO()
                    stderr = io.StringIO()
                    with patch("sys.stdout", stdout), patch("sys.stderr", stderr):
                        self.assertEqual(
                            command_persona_card(SimpleNamespace(**base_args), config), 1
                        )
                    self.assertEqual(stdout.getvalue(), "")
                    self.assertTrue(stderr.getvalue().startswith("memory hook persona-card: %s:" % code))
                    self.assertNotIn("HTTP", stderr.getvalue())

    def test_persona_card_parser_contract(self):
        args = build_parser().parse_args(
            ["persona-card", "--source", "pi", "--person-id", "person-1", "--json"]
        )
        self.assertEqual(args.command, "persona-card")
        self.assertEqual(args.person_id, "person-1")
        self.assertTrue(args.json)

    def test_online_search_uses_two_minute_timeout_and_exposes_frontend_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                hub_url="http://memory.test",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=8,
                state_dir=Path(directory),
            )
            seen = []

            def fake_search_response(client, query, project_id, limit, user_id, **kwargs):
                seen.append((client.config.timeout_seconds, kwargs))
                fact = {
                    "result_id": "memory-1",
                    "source_type": "memory_document",
                    "summary": "历史决策",
                    "text": "这是一段不会进入模型的较长原始记忆。",
                }
                scope = {
                    "mode": "current_plus_referenced",
                    "current_project_id": "maindev",
                    "referenced_project_ids": [],
                    "project_ids": ["maindev"],
                    "resolved_project_ids": ["maindev"],
                }
                audit = {
                    "scope": scope,
                    "stage_a": {
                        "status": "completed",
                        "required_slots": [
                            {"slot_id": "validation", "description": "验证策略"}
                        ],
                        "judgments": [
                            {
                                "rank": 1,
                                "result_id": "memory-1",
                                "rating": 3,
                                "supports_slots": ["validation"],
                                "evidence": "先小范围验证",
                                "rationale": "直接支持",
                                "conflict": "",
                            }
                        ],
                    },
                    "stage_b": {
                        "status": "completed",
                        "input_sources": [
                            {"source_id": "e1", "rank": 1, "result_id": "memory-1"}
                        ],
                        "items": [
                            {
                                "slot_id": "validation",
                                "status": "known",
                                "category": "reusable",
                                "conclusion": "先小范围验证，再根据结果扩大修改范围。",
                                "source_ids": ["e1"],
                            }
                        ],
                        "suppression_reason": None,
                    },
                }
                injection_context = "可复用\n- 验证策略：先小范围验证，再根据结果扩大修改范围。"
                quality = {
                    "mode": "llm",
                    "candidates": 3,
                    "kept": 1,
                    "stage_a": {"status": "completed"},
                    "stage_b": {"status": "completed", "suppression_reason": None},
                }
                raw_response = {
                    "contract_version": "memory-search-results/2",
                    "results": [fact],
                    "scope": scope,
                    "audit": audit,
                    "injection_context": injection_context,
                    "retrieval_id": "r1",
                    "query_hash": "a" * 64,
                    "policy_version": "v2-fts-stage-ab-slots-llm",
                    "quality": quality,
                }
                return {
                    "facts": [fact],
                    "injection_results": None,
                    "injection_context": injection_context,
                    "injection_context_status": "completed",
                    "injection_suppression_reason": None,
                    "injection_context_error": None,
                    "scope": scope,
                    "audit": audit,
                    "raw_response": raw_response,
                    "retrieval": {
                        "retrieval_id": "r1",
                        "query_hash": "a" * 64,
                        "policy_version": "v2-fts-stage-ab-slots-llm",
                    },
                    "quality": quality,
                }

            args = SimpleNamespace(
                query="过去怎么决定的",
                project="maindev",
                limit=3,
                max_chars=4000,
                json=True,
                source="pi",
                session_id="sess-ui",
                write_result_file=True,
                user_id=None,
                display_name=None,
                summary=None,
            )
            stdout = io.StringIO()
            with patch("memory_hook.request_user_profile", return_value=self.profile()), patch.object(
                HubClient, "search_response", fake_search_response
            ), patch("sys.stdout", stdout):
                self.assertEqual(command_search(args, config), 0)

            payload = json.loads(stdout.getvalue())
            self.assertEqual(seen[0][0], 120.0)
            self.assertEqual(seen[0][1]["referenced_project_ids"], [])
            self.assertTrue(seen[0][1]["include_audit"])
            self.assertEqual(payload["project_id"], "maindev")
            self.assertEqual(payload["quality"]["kept"], 1)
            self.assertEqual(payload["context_stats"]["source"], "server_stage_b_context")
            self.assertEqual(payload["context_stats"]["status"], "completed")
            self.assertEqual(payload["context_stats"]["facts_returned"], 1)
            self.assertEqual(payload["context_stats"]["clue_items"], 1)
            self.assertEqual(payload["context_stats"]["source_memories"], 1)
            self.assertEqual(payload["context_stats"]["injected"], 1)
            self.assertEqual(payload["context_stats"]["chars"], len(payload["context"]))
            self.assertEqual(payload["context_stats"]["max_chars"], 4000)
            self.assertEqual(
                payload["context"], "可复用\n- 验证策略：先小范围验证，再根据结果扩大修改范围。"
            )
            self.assertNotIn("不会进入模型", payload["context"])
            self.assertNotIn("Memory 1", payload["context"])
            self.assertNotIn("result_id", payload["context"])
            result_file = Path(payload["result_file"])
            self.assertTrue(result_file.is_file())
            result_text = result_file.read_text(encoding="utf-8")
            self.assertTrue(result_text.startswith("# Memory Hub Recall Result\n\n## 最终注入的记忆正文（完整原文）"))
            first_section = result_text.split("## 本轮摘要", 1)[0]
            self.assertIn("```text\n" + payload["context"] + "\n```", first_section)
            self.assertNotIn("\\n", first_section)
            self.assertIn(
                "候选 `3` 条，LLM 放行 `1` 条，精炼线索 `1` 条，来源记忆 `1` 条",
                result_text,
            )
            self.assertIn("注入字符：", result_text)
            self.assertIn("注入来源：`server_stage_b_context`", result_text)
            self.assertIn("跨 Project 检索 Scope（原始响应）", result_text)
            self.assertIn("服务端 Stage A / Stage B 结构化审计（原始响应）", result_text)
            self.assertIn("服务端最终注入上下文（原始响应）", result_text)
            self.assertIn("客户端上下文与统计（JSON 审计）", result_text)
            self.assertNotIn("模型优先使用", result_text)
            self.assertNotIn("模型可见线索预览", result_text)
            self.assertIn("服务端完整响应（原样）", result_text)
            self.assertIn('"contract_version": "memory-search-results/2"', result_text)
            self.assertIn('"slot_id": "validation"', result_text)
            self.assertIn('"result_id": "memory-1"', result_text)
            self.assertIn("- 验证策略：先小范围验证，再根据结果扩大修改范围。", result_text)
            self.assertIn("历史决策", result_text)
            self.assertIn("session_id: `sess-ui`", result_text)
            self.assertNotIn(str(result_file), payload["context"])

    def test_recall_result_file_includes_source_index(self):
        with tempfile.TemporaryDirectory() as directory:
            config = self.config(directory)
            audit = {
                "stage_a": {
                    "required_slots": [
                        {"slot_id": "entry", "description": "任务对象的定位核验入口"},
                        {"slot_id": "known_pitfalls", "description": "导航构建已知坑"},
                    ],
                    "judgments": [
                        {"rank": 1, "result_id": "mem-1", "rating": 2, "conflict": ""},
                        {"rank": 2, "result_id": "mem-2", "rating": 1,
                         "conflict": "related 缺少原始任务/所选证据的可核验锚点，已自动降级"},
                    ],
                },
                "stage_b": {
                    "status": "completed",
                    "input_sources": [
                        {"source_id": "e1", "rank": 1, "result_id": "mem-1",
                         "provenance": [
                             {"agent_id": "pi", "memory_id": "mem-1",
                              "session_id": "pi:maindev:sess-src", "session_version": 2,
                              "status": "indexed",
                              "content_source": {"layer": "distilled"}},
                         ]},
                    ],
                    "items": [
                        {"slot_id": "entry", "status": "related", "category": "related",
                         "source_ids": ["e1"], "conclusion": "…", "applicability": "仅历史定位线索"},
                        {"slot_id": "known_pitfalls", "status": "unknown", "category": "to_verify",
                         "source_ids": [], "conclusion": "导航构建已知坑：本次召回无可验证证据。"},
                    ],
                    "rendered_items": [
                        {"slot_id": "entry", "status": "related", "source_ids": ["e1"],
                         "rendered_text": "- 任务对象的定位核验入口：…"},
                    ],
                },
            }
            context = "相关线索（非已确认答案）\n- 任务对象的定位核验入口：…"
            result = write_recall_result_file(
                config, source="pi", session_id="sess-cur", project_id="maindev", query="q",
                facts=[], injection_results=None, scope=None, audit=audit,
                server_injection_context=context, injection_context_status="completed",
                injection_suppression_reason=None, injection_context_error=None,
                server_response=None,
                retrieval={"retrieval_id": "r-9", "policy_version": "v2-test"},
                quality={"min_rating": 2}, duration_ms=1,
                context=context, context_stats={}, injected_count=1,
                context_chars=len(context), max_chars=4000,
            )
            text = result.read_text(encoding="utf-8")
            self.assertIn("## 线索来源索引（仅本地审计）", text)
            self.assertIn("session_id `sess-cur`", text)
            self.assertIn("retrieval_id `r-9`", text)
            self.assertIn("任务对象的定位核验入口", text)
            self.assertIn("pi:maindev:sess-src", text)
            self.assertIn("memory `mem-1`", text)
            self.assertIn("内容层 distilled", text)
            # 未覆盖槽位与被降级候选都进入索引
            self.assertIn("`known_pitfalls`：导航构建已知坑", text)
            self.assertIn("mem-2", text)
            self.assertIn("已自动降级", text)
            # 索引出现在摘要之后、JSON 审计之前
            self.assertLess(text.index("## 本轮摘要"), text.index("## 线索来源索引"))
            self.assertLess(text.index("## 线索来源索引"), text.index("## 客户端上下文与统计"))

    def test_recall_result_files_never_overwrite_within_same_second(self):
        with tempfile.TemporaryDirectory() as directory:
            config = self.config(directory)
            common = dict(
                source="pi",
                project_id="maindev",
                facts=[],
                injection_results=None,
                scope=None,
                audit=None,
                server_injection_context=None,
                injection_context_status=None,
                injection_suppression_reason=None,
                injection_context_error=None,
                server_response=None,
                retrieval=None,
                quality=None,
                duration_ms=1,
                context="",
                context_stats={},
                injected_count=0,
                context_chars=0,
                max_chars=4000,
            )
            first = write_recall_result_file(config, session_id="sess-a", query="q1", **common)
            second = write_recall_result_file(config, session_id="sess-b", query="q2", **common)
            self.assertNotEqual(first, second)
            self.assertIn("sess-a", first.read_text(encoding="utf-8"))
            self.assertIn("sess-b", second.read_text(encoding="utf-8"))

    def test_recall_result_preserves_fences_and_shows_empty_client_context(self):
        contexts = (
            "已确认\n- 多行正文\n```python\nprint('example')\n```\n保留字面转义：\\n\n",
            "",
        )
        for context in contexts:
            with self.subTest(context=context), tempfile.TemporaryDirectory() as directory:
                status = "completed" if context else "suppressed_client_validation"
                server_context = context or "未通过校验的服务端正文，不能注入。"
                audit = {"stage_b": {"status": "completed", "items": []}}
                server_response = {"injection_context": server_context, "audit": audit}
                context_stats = {"chars": len(context), "status": status}
                path = write_recall_result_file(
                    self.config(directory),
                    source="pi",
                    session_id="session-a",
                    project_id="project-a",
                    query="查询正文",
                    facts=[{"text": "未注入的候选记忆"}],
                    injection_results=None,
                    scope=None,
                    audit=audit,
                    server_injection_context=server_context,
                    injection_context_status="completed",
                    injection_suppression_reason=None,
                    injection_context_error=None if context else "validation_error",
                    server_response=server_response,
                    retrieval=None,
                    quality=None,
                    duration_ms=1,
                    context=context,
                    context_stats=context_stats,
                    injected_count=1 if context else 0,
                    context_chars=len(context),
                    max_chars=4000,
                )
                result = path.read_text(encoding="utf-8")
                first_section = result.split("## 本轮摘要", 1)[0]
                if context:
                    self.assertIn("````text\n" + context + "\n````", first_section)
                else:
                    self.assertIn("本轮未注入任何记忆正文。", first_section)
                    self.assertNotIn("```text", first_section)
                    self.assertNotIn(server_context, first_section)
                self.assertNotIn("未注入的候选记忆", first_section)
                self.assertNotIn("stage_b", first_section)
                for value in (audit, server_response, {"context_stats": context_stats, "context": context}):
                    self.assertIn(json.dumps(value, ensure_ascii=False, indent=2), result)

    def test_capture_is_durable_and_idempotent_while_server_is_down(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            transcript.write_text(
                json.dumps({"type": "user", "message": {"content": "remember this"}})
                + "\n"
                + json.dumps(
                    {"type": "assistant", "message": {"content": "remembered"}}
                ),
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://127.0.0.1:1",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=0.1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            profile = self.profile()
            first = store.enqueue(profile, "codex", "session-1", str(root), transcript)
            second = store.enqueue(profile, "codex", "session-1", str(root), transcript)

            self.assertTrue(first["inserted"])
            self.assertFalse(second["inserted"])
            self.assertEqual(first["sha256"], second["sha256"])
            self.assertEqual(first["user_id"], "user-a")
            self.assertEqual(store.status()["counts"], {"queued": 1})

            transcript.write_text(
                transcript.read_text(encoding="utf-8")
                + "\n"
                + json.dumps({"type": "user", "message": {"content": "new turn"}}),
                encoding="utf-8",
            )
            third = store.enqueue(profile, "codex", "session-1", str(root), transcript)
            self.assertTrue(third["inserted"])
            self.assertEqual(
                store.status()["counts"], {"queued": 1, "superseded": 1}
            )
            result = flush_pending(store, config, 10)
            self.assertEqual(result["failed"], 1)
            self.assertEqual(
                store.status()["counts"], {"queued": 1, "superseded": 1}
            )

    def test_status_exposes_old_queue_and_recovered_retry_storm(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            transcript.write_text(json.dumps({"type": "user", "message": {"content": "remember"}}))
            store = StateStore(self.config(directory))
            jobs = [store.enqueue(self.profile(), "pi", sid, str(root), transcript)
                    for sid in ("waiting", "recovered")]
            with store.connect() as connection:
                connection.execute("UPDATE jobs SET created_at=100, updated_at=8000, attempts=12 WHERE job_id=?", (jobs[0]["job_id"],))
                connection.execute("UPDATE jobs SET created_at=100, updated_at=8000, attempts=267, state='completed' WHERE job_id=?", (jobs[1]["job_id"],))
            with patch("memory_hook.time.time", return_value=9000):
                health = store.status()["queue_health"]
            self.assertEqual(health["oldest_pending_age_seconds"], 8900)
            self.assertEqual(health["aged_pending_count"], 1)
            self.assertEqual(health["retry_warning_count"], 1)
            self.assertEqual(health["completed_high_retry_7d"], 1)
            self.assertEqual(health["max_completed_attempts_7d"], 267)

    def test_status_explains_terminal_failed_jobs(self):
        # StateStore 旧方法大量使用 sqlite context manager（只 commit 不 close），
        # Windows 测试进程退出前可能仍持数据库句柄；这里关注返回契约而非临时文件清理。
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            transcript.write_text(
                json.dumps({"type": "user", "message": {"content": "remember"}}),
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://127.0.0.1:1",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=0.1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            enqueued = store.enqueue(
                self.profile(), "pi", "failed-session", str(root), transcript
            )
            connection = store.connect()
            try:
                connection.execute(
                    "UPDATE jobs SET state='failed', last_error=?, updated_at=? WHERE job_id=?",
                    ("manual drop for validation", 1234.5, enqueued["job_id"]),
                )
                connection.commit()
            finally:
                connection.close()

            status = store.status()
            self.assertEqual(status["counts"], {"failed": 1})
            self.assertEqual(
                status["terminal_failed"],
                {
                    "count": 1,
                    "latest_failed_at": 1234.5,
                    "latest_error": "manual drop for validation",
                },
            )

    def test_snapshot_keeps_recent_messages_markdown_and_fenced_code(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            records = [
                {"type": "user", "message": {"content": "message %d" % index}}
                for index in range(12)
            ]
            records.append(
                {
                    "type": "assistant",
                    "message": {
                        "content": "# Result\n\nKeep this.\n\n```python\nsecret = 1\n```\n\nDone."
                    },
                }
            )
            transcript.write_text(
                "\n".join(json.dumps(record) for record in records), encoding="utf-8"
            )
            snapshot = build_snapshot(
                transcript,
                "codex",
                "codex:session-1",
                str(root),
                root / "objects",
                self.profile(),
                full_session={"object_name": "codex/session.jsonl", "content_sha256": "ab" * 32},
            )
            try:
                with gzip.open(snapshot.path, "rt", encoding="utf-8") as stored:
                    payload = json.load(stored)
                self.assertEqual(payload["schema_version"], "agent-session/3")
                self.assertEqual(payload["user"]["user_id"], "user-a")
                self.assertEqual(payload["user"]["display_name"], "User A")
                self.assertEqual(len(payload["messages"]), 10)
                self.assertEqual(payload["messages"][0]["content"], "message 3")
                markdown = payload["messages"][-1]["content"]
                self.assertIn("# Result", markdown)
                # 快照保留围栏代码块原文（2026-10-20 策略变更，老快照才剥离）
                self.assertIn("secret = 1", markdown)
                self.assertIs(payload["window"]["fenced_code_removed"], False)
                # 双资产：快照内嵌完整 session 文件指针，不携带 events
                self.assertNotIn("events", payload)
                self.assertEqual(
                    payload["full_session"],
                    {"object_name": "codex/session.jsonl", "content_sha256": "ab" * 32},
                )
            finally:
                snapshot.path.unlink(missing_ok=True)

    def test_project_id_for_cwd_uses_work_root_folder_name_lowercased(self):
        # 隔离 state dir（空临时目录）：本机 project 覆盖与别名都会影响派生，
        # 测试纯 cwd 派生时必须排除这两者，保证跨机器确定性。
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"MEMORY_HOOK_STATE_DIR": directory}, clear=True
        ):
            self.assertEqual(
                project_id_for_cwd(str(Path(directory) / "Memory-Hub"), "agent-history"), "memory-hub"
            )
            self.assertEqual(project_id_for_cwd(str(Path(directory) / "MainDev"), "agent-history"), "maindev")
            self.assertEqual(
                project_id_for_cwd(str(Path(directory) / "ObsidianVault"), "agent-history"),
                "obsidianvault",
            )
            self.assertEqual(project_id_for_cwd("/home/sun/My App", "agent-history"), "my-app")
            self.assertEqual(project_id_for_cwd("", "agent-history"), "agent-history")

    def test_project_id_for_orca_worktree_derives_repo_name(self):
        # Orca worktree（…/orca/workspaces/<repo>/<worktree>）归并到主仓 project，
        # 防止每个一次性 worktree 生成独立 project/图谱 group（2026-09-07
        # memory-hub-attribution-project 碎片事故）。路径段规则统一分隔符，
        # Windows 风格路径串在任意平台都应命中。
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"MEMORY_HOOK_STATE_DIR": directory}, clear=True
        ):
            self.assertEqual(
                project_id_for_cwd(
                    "/Users/sun/orca/workspaces/memory-hub/memory-hub-attribution-project",
                    "agent-history",
                ),
                "memory-hub",
            )
            self.assertEqual(
                project_id_for_cwd(
                    "/Users/sun/orca/workspaces/ObsidianVault/luc-56-stage-1-typescript",
                    "agent-history",
                ),
                "obsidianvault",
            )
            self.assertEqual(
                project_id_for_cwd(
                    "D:\\orca\\workspaces\\ObsidianVault\\wt-1", "agent-history"
                ),
                "obsidianvault",
            )

    def test_project_id_for_linked_worktree_derives_main_repo_name(self):
        # git linked worktree（不在 orca/workspaces 下的）归并到主检出目录名；
        # 主检出与非 git 目录维持 cwd 末级派生。git 不可用时跳过。
        if shutil.which("git") is None:
            self.skipTest("git not available")
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"MEMORY_HOOK_STATE_DIR": directory}, clear=True
        ):
            main = Path(directory) / "memory-hub"
            worktree = Path(directory) / "elsewhere" / "memory-hub-fix-1"
            subprocess.run(
                ["git", "init", str(main)], check=True, capture_output=True
            )
            subprocess.run(
                [
                    "git", "-C", str(main),
                    "-c", "user.email=test@test", "-c", "user.name=test",
                    "commit", "--allow-empty", "-m", "init",
                ],
                check=True,
                capture_output=True,
            )
            worktree.parent.mkdir()
            subprocess.run(
                ["git", "-C", str(main), "worktree", "add", str(worktree), "--detach"],
                check=True,
                capture_output=True,
            )
            self.assertEqual(
                project_id_for_cwd(str(worktree), "agent-history"), "memory-hub"
            )
            # 主检出：--git-dir == --git-common-dir，维持 cwd 末级派生
            self.assertEqual(
                project_id_for_cwd(str(main), "agent-history"), "memory-hub"
            )
            # 非 git 目录：git 快速失败，维持 cwd 末级派生
            plain = Path(directory) / "plain-dir"
            plain.mkdir()
            self.assertEqual(
                project_id_for_cwd(str(plain), "agent-history"), "plain-dir"
            )
            # worktree 已删除（清理后归档补传场景）：isdir 短路，回退末级派生
            self.assertEqual(
                project_id_for_cwd(
                    str(Path(directory) / "gone" / "deleted-wt"), "agent-history"
                ),
                "deleted-wt",
            )

    def test_machine_project_overrides_cwd_derivation(self):
        # 本机级 project 别名一旦写入 state dir/project-aliases.local.json，
        # 覆盖共享模板的 cwd 派生（"*" 为 catch-all），与其他机器的项目完全隔离。
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"MEMORY_HOOK_STATE_DIR": directory}, clear=True
        ):
            self.assertEqual(
                project_id_for_cwd("/work/maindev", "agent-history"), "maindev"
            )
            (Path(directory) / "project-aliases.local.json").write_text(
                json.dumps({"aliases": {"*": "nas"}}), encoding="utf-8"
            )
            self.assertEqual(project_id_for_cwd("/work/maindev", "agent-history"), "nas")
            self.assertEqual(project_id_for_cwd("/work/whatever", "agent-history"), "nas")

    def test_local_project_aliases_specific_entry_wins_over_catch_all(self):
        # 本机映射是字典：具体条目优先，未命中才落到 "*" catch-all。
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"MEMORY_HOOK_STATE_DIR": directory}, clear=True
        ):
            (Path(directory) / "project-aliases.local.json").write_text(
                json.dumps({"aliases": {"memory-hub": "memory-hub", "*": "nas"}}),
                encoding="utf-8",
            )
            self.assertEqual(
                project_id_for_cwd("/work/memory-hub", "agent-history"), "memory-hub"
            )
            self.assertEqual(project_id_for_cwd("/work/other", "agent-history"), "nas")

    def test_upload_uses_job_project_and_source_agent(self):
        # 归档归属跟随 job：project 取捕获时的工作目录名，agent 取捕获来源，
        # 不随当前进程 config（默认 claude-code-mac / agent-history）漂移。
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            transcript.write_text(
                json.dumps({"type": "user", "message": {"content": "修复归档的项目与来源归属"}}),
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://memory.test",
                default_user_id="user-a",
                agent_id="claude-code-mac",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            store.enqueue(
                self.profile(), "pi", "session-1", str(root), transcript, "memory-hub"
            )
            job = store.queued(1)[0]
            client = HubClient(config)
            calls = []

            def fake_request(method, path, project_id, user_id, **kwargs):
                calls.append((method, path, project_id, user_id, kwargs))
                if method == "GET" and path.startswith("/v1/sessions/"):
                    return None if kwargs.get("allow_404") else {}
                if path == "/v1/files/uploads":
                    return {"upload_id": "u-1", "file_id": "f-1"}
                if path.startswith("/v1/files/"):
                    return {"status": "available"}
                if method == "PUT" and path.endswith("/versions"):
                    return {"version": 1}
                if path == "/v1/memories":
                    return {"memory_id": "m-1", "status": "dry_run"}
                return {}

            client.request = fake_request
            result = client.upload_job(job)
            self.assertEqual(result["status"], "captured")
            self.assertTrue(calls)
            for _, _, project_id, _, kwargs in calls:
                self.assertEqual(project_id, "memory-hub")
                self.assertEqual(kwargs.get("agent_id"), "pi")
            memory_call = calls[-1]
            self.assertEqual(memory_call[4]["json_body"]["agent_id"], "pi")
            self.assertEqual(memory_call[4]["json_body"]["project_id"], "memory-hub")

    def test_upload_sends_full_file_and_snapshot_with_pointer(self):
        # 双资产（ADR-009）：enqueue 时构建 full 包 + 快照；upload 时先传 full
        # （命名对象覆盖写）再传快照（CAS），commit 关联 full_file_id。
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            root = Path(directory)
            transcript = root / "2026-08-18T00-00-00-000Z_abc-123.jsonl"
            transcript.write_text(
                "\n".join(
                    [
                        json.dumps({"type": "session", "version": 3, "id": "abc-123"}),
                        json.dumps({"type": "message", "message": {"role": "user", "content": "帮我修复登录接口的鉴权问题，token 过期后没有自动刷新"}}),
                        json.dumps({"type": "message", "message": {"role": "assistant", "content": "已在 refresh 拦截器里补上重试逻辑，并加了回归测试"}}),
                    ]
                ),
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://memory.test",
                default_user_id="user-a",
                agent_id="pi",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            store.enqueue(
                self.profile(), "pi", "abc-123", str(root), transcript, "maindev"
            )
            job = store.queued(1)[0]
            # spool 里固化了 full 副本
            self.assertTrue(job["full_path"])
            self.assertTrue(Path(job["full_path"]).is_file())

            client = HubClient(config)
            uploads = []

            def fake_request(method, path, project_id, user_id, **kwargs):
                if method == "GET" and path.startswith("/v1/sessions/"):
                    return None if kwargs.get("allow_404") else {}
                if path == "/v1/files/uploads":
                    body = kwargs.get("json_body") or {}
                    uploads.append(body)
                    return {"upload_id": "u-%d" % len(uploads), "file_id": "f-%d" % len(uploads)}
                if path.startswith("/v1/files/"):
                    return {"status": "available"}
                if method == "PUT" and path.endswith("/versions"):
                    return {"version": 1}
                if path == "/v1/memories":
                    return {"memory_id": "m-1", "status": "dry_run"}
                return {}

            client.request = fake_request
            result = client.upload_job(job)
            self.assertEqual(result["status"], "captured")
            self.assertEqual(result["full_file_id"], "f-1")
            # 两次上传：full（带 object_name）在前，快照（CAS）在后
            self.assertEqual(len(uploads), 2)
            self.assertEqual(uploads[0]["object_name"], "pi/2026-08-18T00-00-00-000Z_abc-123.jsonl")
            self.assertNotIn("object_name", uploads[1])
            # 快照 /3 内嵌指针指向 full 的内容 sha
            import gzip as _gzip
            snapshot_payload = json.loads(
                _gzip.decompress(Path(job["snapshot_path"]).read_bytes()).decode("utf-8")
            )
            self.assertEqual(snapshot_payload["schema_version"], "agent-session/3")
            self.assertEqual(
                snapshot_payload["full_session"]["object_name"],
                "pi/2026-08-18T00-00-00-000Z_abc-123.jsonl",
            )
            self.assertEqual(
                snapshot_payload["full_session"]["content_sha256"], job["full_sha256"]
            )
            self.assertNotIn("events", snapshot_payload)
            # 完整包携带全量 events（含 session 元事件）
            full_payload = json.loads(
                _gzip.decompress(Path(job["full_path"]).read_bytes()).decode("utf-8")
            )
            self.assertEqual(full_payload["schema_version"], "agent-session-full/1")
            self.assertEqual(full_payload["event_count"], 3)
            self.assertEqual(full_payload["source"]["format"], "jsonl")

    def test_hub_headers_use_request_user_not_process_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                hub_url="http://memory.test",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=1,
                state_dir=Path(directory),
            )
            headers = HubClient(config).headers("project-a", "user-b")
            self.assertEqual(headers["X-User-Id"], "user-b")
            self.assertEqual(headers["X-Agent-Id"], "test-agent")

    def test_spool_keeps_same_session_snapshot_separate_per_user(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            transcript.write_text(
                json.dumps({"type": "user", "message": {"content": "same"}}),
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://memory.test",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            first = store.enqueue(
                self.profile("user-a", "User A"),
                "codex",
                "session-1",
                str(root),
                transcript,
            )
            second = store.enqueue(
                self.profile("user-b", "User B"),
                "codex",
                "session-1",
                str(root),
                transcript,
            )
            self.assertTrue(first["inserted"])
            self.assertTrue(second["inserted"])
            self.assertEqual(store.status()["counts"], {"queued": 2})
            rows = store.queued(10)
            self.assertEqual({row["user_id"] for row in rows}, {"user-a", "user-b"})
            self.assertEqual(len({row["snapshot_path"] for row in rows}), 2)

    def test_search_and_memory_write_carry_request_user(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            transcript.write_text(
                json.dumps({"type": "user", "message": {"content": "remember"}}),
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://memory.test",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            store.enqueue(
                self.profile("user-b", "User B"),
                "codex",
                "session-1",
                str(root),
                transcript,
            )
            job = store.queued(1)[0]
            client = HubClient(config)
            calls = []

            def fake_request(method, path, project_id, user_id, **kwargs):
                calls.append((method, path, project_id, user_id, kwargs))
                if path == "/v1/memories/search-v2":
                    return {"results": []}
                return {"memory_id": "memory-1", "status": "pending"}

            client.request = fake_request
            response = client.search_response(
                "query",
                "project-a",
                5,
                "user-b",
                referenced_project_ids=["project-b"],
                include_audit=True,
            )
            self.assertEqual(response["facts"], [])
            client.ensure_memory(job, 1, "file-1")

            search_call = calls[0]
            # user_id 通过位置参数传入并体现在 X-User-Id 头，不再放在请求体。
            self.assertEqual(search_call[3], "user-b")
            self.assertEqual(search_call[1], "/v1/memories/search-v2")
            self.assertEqual(search_call[4]["json_body"]["schema_version"], "memory-search/2")
            self.assertEqual(search_call[4]["json_body"]["quality_mode"], "llm")
            self.assertEqual(
                search_call[4]["json_body"]["referenced_project_ids"], ["project-b"]
            )
            self.assertTrue(search_call[4]["json_body"]["include_audit"])
            self.assertNotIn("user_id", search_call[4]["json_body"])
            memory_call = calls[1]
            self.assertEqual(memory_call[3], "user-b")
            self.assertEqual(memory_call[4]["json_body"]["scope_type"], "project")
            self.assertNotIn("user_id", memory_call[4]["json_body"])

    def test_search_falls_back_to_v1_during_server_rollout(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                hub_url="http://memory.test",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=1,
                state_dir=Path(directory),
            )
            client = HubClient(config)
            paths = []

            def fake_request(method, path, project_id, user_id, **kwargs):
                paths.append(path)
                if path == "/v1/memories/search-v2":
                    raise HubError("HTTP 404: endpoint not found")
                return {"facts": [{"fact": "legacy exact fact"}]}

            client.request = fake_request
            self.assertEqual(
                client.search("query", "project-a", 5, "user-a"),
                [{"fact": "legacy exact fact"}],
            )
            self.assertEqual(paths, ["/v1/memories/search-v2", "/v1/memories/search"])

    def test_search_does_not_treat_cross_project_404_as_missing_v2_endpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                hub_url="http://memory.test",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=1,
                state_dir=Path(directory),
            )
            client = HubClient(config)
            paths = []

            def fake_request(method, path, project_id, user_id, **kwargs):
                paths.append(path)
                raise HubError(
                    "HTTP 404: referenced project not found",
                    status_code=404,
                    error_code="REFERENCED_PROJECT_NOT_FOUND",
                )

            client.request = fake_request
            with self.assertRaisesRegex(HubError, "referenced project not found"):
                client.search_response(
                    "query",
                    "project-a",
                    5,
                    "user-a",
                    referenced_project_ids=["missing-project"],
                )
            self.assertEqual(paths, ["/v1/memories/search-v2"])

    def test_search_does_not_bypass_llm_gate_on_v2_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                hub_url="http://memory.test",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=1,
                state_dir=Path(directory),
            )
            client = HubClient(config)
            paths = []

            def fake_request(method, path, project_id, user_id, **kwargs):
                paths.append(path)
                raise HubError("HTTP 503: RETRIEVAL_JUDGE_UNAVAILABLE")

            client.request = fake_request
            with self.assertRaises(HubError):
                client.search("query", "project-a", 5, "user-a")
            self.assertEqual(paths, ["/v1/memories/search-v2"])

    def test_search_response_exposes_retrieval_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                hub_url="http://memory.test",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=1,
                state_dir=Path(directory),
            )
            client = HubClient(config)
            scope = {
                "mode": "current_plus_referenced",
                "current_project_id": "project-a",
                "referenced_project_ids": ["project-b"],
                "project_ids": ["project-a", "project-b"],
                "resolved_project_ids": ["project-a", "project-b"],
            }
            audit = {
                "scope": scope,
                "stage_a": {"status": "completed", "required_slots": []},
                "stage_b": {
                    "status": "completed",
                    "input_sources": [],
                    "items": [],
                    "suppression_reason": None,
                },
            }
            raw_response = {
                "contract_version": "memory-search-results/2",
                "results": [{"result_id": "memory-1", "text": "answer"}],
                "scope": scope,
                "audit": audit,
                "injection_context": "已确认\n- 任务所需结论：actionable answer",
                "retrieval_id": "retrieval-1",
                "query_hash": "a" * 64,
                "policy_version": "v2-fts-stage-ab-slots-llm",
                "quality": {
                    "mode": "llm",
                    "candidates": 2,
                    "kept": 1,
                    "stage_a": {"status": "completed"},
                    "stage_b": {"status": "completed", "suppression_reason": None},
                },
            }
            client.request = lambda *args, **kwargs: raw_response

            response = client.search_response(
                "query",
                "project-a",
                5,
                "user-a",
                referenced_project_ids=["project-b"],
                include_audit=True,
            )

            self.assertEqual(response["facts"][0]["result_id"], "memory-1")
            self.assertIsNone(response["injection_results"])
            self.assertEqual(
                response["injection_context"],
                "已确认\n- 任务所需结论：actionable answer",
            )
            self.assertEqual(response["injection_context_status"], "completed")
            self.assertIsNone(response["injection_suppression_reason"])
            self.assertIsNone(response["injection_context_error"])
            self.assertEqual(response["scope"], scope)
            self.assertEqual(response["audit"], audit)
            self.assertIs(response["raw_response"], raw_response)
            self.assertEqual(response["retrieval"]["retrieval_id"], "retrieval-1")
            self.assertEqual(response["quality"]["kept"], 1)

    def test_search_response_rejects_model_visible_provenance_and_falls_back(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                hub_url="http://memory.test",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=1,
                state_dir=Path(directory),
            )
            client = HubClient(config)
            client.request = lambda *args, **kwargs: {
                "results": [{"result_id": "memory-1", "text": "raw answer"}],
                "injection_context": "[Memory 1 | project=x | result=memory-1] answer",
                "audit": {"scope": {}, "stage_a": {}, "stage_b": {}},
                "scope": {},
                "retrieval_id": "retrieval-1",
                "query_hash": "a" * 64,
                "policy_version": "v2-fts-stage-ab-slots-llm",
                "quality": {
                    "mode": "llm",
                    "candidates": 1,
                    "kept": 1,
                    "stage_a": {"status": "completed"},
                    "stage_b": {"status": "completed", "suppression_reason": None},
                },
            }

            response = client.search_response("query", "project-a", 5, "user-a")
            context, count, source = format_recall_context(
                response["facts"],
                response["injection_results"],
                4000,
                injection_context=response["injection_context"],
                injection_context_status=response["injection_context_status"],
            )

            self.assertIsNone(response["injection_context"])
            self.assertEqual(response["injection_context_error"], "invalid_injection_context")
            self.assertEqual(context, "")
            self.assertEqual(count, 0)
            self.assertEqual(source, "suppressed_no_server_context")

    def test_search_response_preserves_explicit_empty_stage_b_without_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                hub_url="http://memory.test",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=1,
                state_dir=Path(directory),
            )
            client = HubClient(config)
            client.request = lambda *args, **kwargs: {
                "results": [{"result_id": "memory-1", "text": "raw answer"}],
                "injection_context": "",
                "scope": {"project_ids": ["project-a"]},
                "audit": {
                    "scope": {"project_ids": ["project-a"]},
                    "stage_a": {"status": "completed"},
                    "stage_b": {
                        "status": "suppressed_invalid",
                        "suppression_reason": "synthesis_invalid",
                        "items": [],
                        "input_sources": [],
                    },
                },
                "retrieval_id": "retrieval-1",
                "query_hash": "a" * 64,
                "policy_version": "v2-fts-stage-ab-slots-llm",
                "quality": {
                    "mode": "llm",
                    "candidates": 1,
                    "kept": 1,
                    "stage_a": {"status": "completed"},
                    "stage_b": {
                        "status": "suppressed_invalid",
                        "suppression_reason": "synthesis_invalid",
                    },
                },
            }

            response = client.search_response("query", "project-a", 5, "user-a")
            context, count, source = format_recall_context(
                response["facts"],
                response["injection_results"],
                4000,
                injection_context=response["injection_context"],
                injection_context_status=response["injection_context_status"],
            )

            self.assertEqual(response["injection_context"], "")
            self.assertEqual(response["injection_context_status"], "suppressed_invalid")
            self.assertEqual(response["injection_suppression_reason"], "synthesis_invalid")
            self.assertIsNone(response["injection_context_error"])
            self.assertEqual((context, count, source), ("", 0, "server_suppressed_invalid"))

    def test_search_response_rejects_injection_mapping_that_cannot_be_audited(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                hub_url="http://memory.test",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=1,
                state_dir=Path(directory),
            )
            client = HubClient(config)
            client.request = lambda *args, **kwargs: {
                "results": [{"result_id": "memory-1", "text": "answer"}],
                "injection_results": [
                    {"result_id": "missing-memory", "rank": 1, "text": "orphan digest"}
                ],
                "retrieval_id": "retrieval-1",
                "query_hash": "a" * 64,
                "policy_version": "v2-fts-judge14-evolution-injection-llm",
            }

            with self.assertRaisesRegex(HubError, "invalid injection result mapping"):
                client.search_response("query", "project-a", 5, "user-a")

    def test_feedback_v2_falls_back_to_v1_for_old_hub(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                hub_url="http://memory.test",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=1,
                state_dir=Path(directory),
            )
            client = HubClient(config)
            bodies = []

            def fake_request(method, path, project_id, user_id, **kwargs):
                body = kwargs["json_body"]
                bodies.append(body)
                if body["schema_version"] == "memory-feedback/2":
                    raise HubError("HTTP 400: unsupported schema")
                return {"accepted": True, "feedback_id": "feedback-1"}

            client.request = fake_request
            result = client.feedback(
                "memory-1",
                "irrelevant",
                "project-a",
                "user-a",
                session_id="session-1",
                retrieval_id="retrieval-1",
                query_hash="a" * 64,
                policy_version="v2-fts-top3",
                candidate_rank=2,
                rating=0,
            )

            self.assertTrue(result["accepted"])
            self.assertEqual(
                [body["schema_version"] for body in bodies],
                ["memory-feedback/2", "memory-feedback/1"],
            )
            self.assertEqual(bodies[0]["rating"], 0)
            self.assertEqual(bodies[1]["feedback_type"], "irrelevant")

    def _recall_args(self, source="claude"):
        return SimpleNamespace(
            source=source,
            user_id=None,
            display_name=None,
            summary=None,
            limit=6,
            max_chars=4000,
            timeout_seconds=120,
        )

    @staticmethod
    def _recall_payload(root, session_id="sess-1", prompt="怎么配置 recall 钩子"):
        return json.dumps(
            {
                "session_id": session_id,
                "cwd": str(root),
                "prompt": prompt,
                "hook_event_name": "UserPromptSubmit",
            }
        )

    def test_read_hook_input_decodes_utf8_bytes_with_chinese(self):
        # 真实 hook 经管道写入 UTF-8 字节；Windows 上 sys.stdin 默认本地代码页，
        # 中文 prompt 必须按 UTF-8 显式解码，否则 read_hook_input 返回 {}。
        payload = json.dumps(
            {"session_id": "s-utf8", "cwd": "D:/x", "prompt": "显式关闭 thinking"}
        ).encode("utf-8")

        class FakeStdin:
            def __init__(self, data):
                self.buffer = io.BytesIO(data)

        with patch("sys.stdin", FakeStdin(payload)):
            hook = read_hook_input()
        self.assertEqual(hook.get("prompt"), "显式关闭 thinking")

    def test_recall_injects_on_first_prompt_and_dedupes_session(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            root = Path(directory)
            config = Config(
                hub_url="http://memory.test",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=1,
                state_dir=root / "state",
            )
            fact = {
                "result_id": "m1",
                "source_type": "memory_document",
                "summary": "recall 配置方法",
                "text": "原始长文不应进入 recall 注入。",
                "provenance": [
                    {"project_id": "memory-hub", "session_id": "s1", "memory_id": "m1"}
                ],
            }
            calls = []

            def fake_search_response(self_client, query, project_id, limit, user_id, **kwargs):
                calls.append((query, project_id, limit, user_id, kwargs))
                return {
                    "facts": [fact],
                    "injection_results": None,
                    "injection_context": "可复用\n- Recall 挂点：在 UserPromptSubmit 挂 recall 子命令。",
                    "injection_context_status": "completed",
                    "injection_suppression_reason": None,
                    "injection_context_error": None,
                    "audit": {
                        "stage_b": {
                            "items": [{"slot_id": "recall_hook", "status": "known", "source_ids": ["e1"],
                                       "conclusion": "在 UserPromptSubmit 挂 recall 子命令。"}],
                            "input_sources": [{"source_id": "e1", "result_id": "m1"}],
                        }
                    },
                    "scope": {"project_ids": [project_id]},
                    "retrieval": {"retrieval_id": "r1"},
                    "quality": {
                        "mode": "llm",
                        "candidates": 3,
                        "kept": 1,
                        "stage_a": {"status": "completed"},
                        "stage_b": {"status": "completed", "suppression_reason": None},
                    },
                }

            with patch.object(HubClient, "search_response", fake_search_response):
                stdout = io.StringIO()
                with patch("sys.stdin", io.StringIO(self._recall_payload(root))), patch(
                    "sys.stdout", stdout
                ):
                    self.assertEqual(command_recall(self._recall_args(), config), 0)
                first = stdout.getvalue()
                self.assertIn("自动首轮预热", first)
                self.assertIn("候选 3 条，LLM 放行 1 条，精炼线索 1 条，来源记忆 1 条", first)
                self.assertIn("Recall 挂点", first)
                self.assertNotIn("recall 配置方法", first)
                self.assertNotIn("原始长文", first)
                self.assertNotIn("[Memory", first)
                self.assertEqual(len(calls), 1)
                query, project_id, limit, user_id, kwargs = calls[0]
                self.assertIn(root.name, query)
                self.assertIn("怎么配置 recall 钩子", query)
                self.assertEqual(limit, 6)
                self.assertEqual(user_id, "user-a")
                self.assertEqual(kwargs["referenced_project_ids"], [])
                self.assertTrue(kwargs["include_audit"])
                # 同 session 第二个 prompt：不再查询、不再注入。
                stdout2 = io.StringIO()
                with patch("sys.stdin", io.StringIO(self._recall_payload(root))), patch(
                    "sys.stdout", stdout2
                ):
                    self.assertEqual(command_recall(self._recall_args(), config), 0)
                self.assertEqual(stdout2.getvalue(), "")
                self.assertEqual(len(calls), 1)

    def test_recall_disabled_env_skips_before_marker(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            root = Path(directory)
            config = Config(
                hub_url="http://memory.test",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=1,
                state_dir=root / "state",
            )
            stdout = io.StringIO()
            with patch.dict(os.environ, {"MEMORY_HOOK_RECALL": "0"}), patch(
                "sys.stdin", io.StringIO(self._recall_payload(root))
            ), patch("sys.stdout", stdout):
                self.assertEqual(command_recall(self._recall_args(), config), 0)
            self.assertEqual(stdout.getvalue(), "")
            # disabled 不登记 marker：恢复后首个 prompt 仍会召回。
            self.assertFalse((root / "state" / "recall-markers").exists())

    def test_recall_hub_error_fails_open_silently(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            root = Path(directory)
            config = Config(
                hub_url="http://memory.test",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=1,
                state_dir=root / "state",
            )

            def failing_search(self_client, query, project_id, limit, user_id, **kwargs):
                raise HubError("HTTP 503: GRAPHITI_UNAVAILABLE")

            stdout = io.StringIO()
            stderr = io.StringIO()
            with patch.object(HubClient, "search_response", failing_search), patch(
                "sys.stdin", io.StringIO(self._recall_payload(root))
            ), patch("sys.stdout", stdout), patch("sys.stderr", stderr):
                # 恒 exit 0：非零会阻塞 UserPromptSubmit。
                self.assertEqual(command_recall(self._recall_args(), config), 0)
            self.assertEqual(stdout.getvalue(), "")
            self.assertIn("GRAPHITI_UNAVAILABLE", stderr.getvalue())
            # 失败也登记 marker，同 session 后续 prompt 不重试。
            markers = list((root / "state" / "recall-markers").iterdir())
            self.assertEqual(len(markers), 1)

    def test_recall_low_signal_skips_then_short_task_preserves_intent(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            root = Path(directory)
            config = Config(
                hub_url="http://memory.test",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=1,
                state_dir=root / "state",
            )
            calls = []

            def fake_search_response(self_client, query, project_id, limit, user_id, **kwargs):
                calls.append(query)
                return {"facts": [], "retrieval": None, "quality": {"candidates": 0, "kept": 0}}

            with patch.object(HubClient, "search_response", fake_search_response):
                stdout = io.StringIO()
                with patch(
                    "sys.stdin",
                    io.StringIO(self._recall_payload(root, session_id="sess-2", prompt="hi!")),
                ), patch("sys.stdout", stdout):
                    self.assertEqual(command_recall(self._recall_args(), config), 0)
                self.assertEqual(stdout.getvalue(), "")
                self.assertEqual(calls, [])
                self.assertFalse((root / "state" / "recall-markers").exists())

                with patch(
                    "sys.stdin",
                    io.StringIO(self._recall_payload(root, session_id="sess-2", prompt="修复")),
                ), patch("sys.stdout", io.StringIO()):
                    self.assertEqual(command_recall(self._recall_args(), config), 0)
                self.assertEqual(len(calls), 1)
                self.assertIn("修复", calls[0])
                self.assertNotIn("项目概况", calls[0])
                self.assertIn(root.name, calls[0])
                self.assertEqual(len(list((root / "state" / "recall-markers").iterdir())), 1)

    def test_format_context_exposes_structured_provenance_with_bounded_text(self):
        output = format_context(
            [
                {
                    "source_type": "memory_document",
                    "summary": "DT 静态网格同步",
                    "text": "删除 10 条，最终 214 行。",
                    "provenance": [
                        {
                            "project_id": "maindev",
                            "session_id": "pi:maindev:session-a",
                            "memory_id": "memory-a",
                        }
                    ],
                }
            ],
            2000,
        )
        self.assertIn("source=memory_document", output)
        self.assertIn("project=maindev", output)
        self.assertIn("session=pi:maindev:session-a", output)
        self.assertIn("摘要：DT 静态网格同步", output)
        self.assertIn("删除 10 条，最终 214 行", output)

    def test_extract_referenced_projects_from_intent_only(self):
        with tempfile.TemporaryDirectory() as directory:
            registry = Path(directory) / "workspaces.json"
            registry.write_text(
                json.dumps(
                    {
                        "bindings": {
                            "autoserver-deveops": {
                                "memoryProject": "admin_sun_depot_7184",
                                "localAliases": ["devops-main"],
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            query = (
                "obsidianvault 任务: 联动 ws:autoserver-deveops 和 project:maindev，"
                "再次引用 ws:autoserver-deveops\n上下文:\n日志里出现 project:noise"
            )
            with patch.dict(
                os.environ,
                {"AGENT_CONTROL_REGISTRY_PATH": str(registry)},
            ):
                self.assertEqual(
                    extract_referenced_project_ids(query, "obsidianvault"),
                    ["admin_sun_depot_7184", "maindev"],
                )
                self.assertEqual(
                    extract_referenced_project_ids(
                        "任务: ws:devops-main", "obsidianvault"
                    ),
                    ["admin_sun_depot_7184"],
                )
                with self.assertRaisesRegex(HubError, "too many referenced projects"):
                    extract_referenced_project_ids(
                        "任务: " + " ".join("ws:p%d" % index for index in range(9)),
                        "obsidianvault",
                    )

    def test_format_context_reports_actual_injected_count(self):
        output, injected = format_context_with_count(
            [
                {"text": "A" * 500},
                {"text": "B" * 500},
            ],
            700,
        )
        self.assertEqual(injected, 1)
        self.assertIn("A" * 100, output)
        self.assertNotIn("B" * 100, output)

    def test_format_recall_context_never_falls_back_to_candidate_digests(self):
        facts = [
            {
                "result_id": "memory-%d" % index,
                "source_type": "memory_document",
                "text": ("raw-%d-" % index) + ("X" * 1200),
            }
            for index in range(1, 6)
        ]
        injection_results = [
            {
                "result_id": "memory-%d" % index,
                "rank": index + 3,
                "text": "digest-%d: E_SYNC_%d" % (index, index),
            }
            for index in range(1, 6)
        ]

        output, injected, source = format_recall_context(
            facts, injection_results, 4000
        )

        self.assertEqual(source, "suppressed_no_server_context")
        self.assertEqual(injected, 0)
        self.assertEqual(output, "")

    def test_strip_skill_wrapper_recovers_real_user_text(self):
        wrapped = (
            '<skill name="memory-hub" location="x">\n整份 SKILL.md 模板内容\n</skill>\n\n'
            "check & install"
        )
        self.assertEqual(strip_skill_wrapper(wrapped), "check & install")
        self.assertEqual(strip_skill_wrapper("普通消息"), "普通消息")
        self.assertEqual(strip_skill_wrapper('<skill name="x">只有模板</skill>'), "")

    def test_strip_claude_skill_body_uses_arguments_or_placeholder(self):
        body = (
            "Base directory for this skill: D:\\Github\\Vault\\.claude\\skills\\angelscript-sync\n\n"
            "# AngelScript 双向增量同步\n一次任务只执行一个方向。\n"
        )
        self.assertEqual(strip_skill_wrapper(body), "[调用技能 angelscript-sync]")
        self.assertEqual(
            strip_skill_wrapper(body + "\nARGUMENTS: maindev → unrealengine-angelscript"),
            "maindev → unrealengine-angelscript",
        )
        self.assertEqual(
            strip_skill_wrapper("Base directory for this skill: /x/.claude/skills/demo/\n# Demo"),
            "[调用技能 demo]",
        )
        # 正文中途提到这句话的普通消息不受影响。
        normal = "为什么首个目标里出现 Base directory for this skill: 这行？"
        self.assertEqual(strip_skill_wrapper(normal), normal)

    def test_session_user_texts_skips_claude_skill_body_as_first_goal(self):
        pairs = [
            ("user", "Base directory for this skill: /x/.claude/skills/memory-review\n\n# 审核\n规则一"),
            ("assistant", "开始扫描"),
            ("user", "只处理 duplicate"),
            ("assistant", "已处理"),
        ]
        _texts, first_user, last_user, _result = session_user_texts(pairs)
        self.assertEqual(first_user, "[调用技能 memory-review]")
        self.assertNotIn("规则一", first_user)
        self.assertEqual(last_user, "只处理 duplicate")

    def test_is_noise_user_text_cmd_caret_escaped_wrapper(self):
        # 自动化任务 prompt 经 cmd 传入后 `<!--` 被转义为 `^<^!--`，还原后仍应判噪声。
        escaped = "^<^!-- memory-hub:no-recall --^> 执行 PL 每日代码变更日报 workflow"
        self.assertTrue(is_noise_user_text(escaped))
        self.assertTrue(is_noise_user_text("<!-- memory-hub:no-recall --> 执行日报"))
        self.assertFalse(heuristic_meaningful([escaped]))
        # 幂号等非转义用法的 ^ 不受影响，正常提问不判噪声。
        self.assertFalse(is_noise_user_text("2^3 怎么算"))
        self.assertFalse(is_noise_user_text("帮我排查并修复内存泄漏"))

    def test_head_tail_sample_keeps_goal_and_tail(self):
        seq = ["msg-%d" % i for i in range(12)]
        self.assertEqual(
            head_tail_sample(seq),
            ["msg-0", "msg-1", "msg-2", "msg-3", "msg-8", "msg-9", "msg-10", "msg-11"],
        )
        self.assertEqual(head_tail_sample(["a", "b"]), ["a", "b"])

    def test_classify_snapshot_uses_whole_session_not_tail(self):
        # 整会话判定：结尾的「commit」不能盖掉前段的真实任务。
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                hub_url="http://127.0.0.1:1",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=0.1,
                state_dir=Path(directory) / "state",
            )
            user_texts = ["帮我排查并修复内存泄漏", "再补个回归测试", "commit"]
            captured = {}

            def fake_llm(texts, last_assistant):
                captured["texts"] = list(texts)
                return {"title": "修复内存泄漏", "meaningful": True}

            with patch("memory_hook.llm_classify_session", fake_llm):
                title, meaningful = classify_snapshot(
                    config, "sha-whole-1", user_texts, "已提交。"
                )
            self.assertTrue(meaningful)
            self.assertEqual(title, "修复内存泄漏")
            # LLM 必须拿到整个会话的用户消息，而不是只有尾部一条。
            self.assertEqual(captured["texts"], user_texts)

            # LLM 不可用时启发式同样基于整会话：标题取首个非噪声消息（目标），
            # 而不是尾部例行消息。
            with patch.dict(os.environ, {"MEMORY_HUB_TITLE_LLM": "0"}):
                title, meaningful = classify_snapshot(
                    config, "sha-whole-2", user_texts, "已提交。"
                )
            self.assertTrue(meaningful)
            self.assertEqual(title, "帮我排查并修复内存泄漏")

    def test_ensure_memory_distilled_keeps_first_user_goal(self):
        # 用户目标必须保留：取整会话首个真实用户消息（skill 包装剥离），
        # 尾部「commit」只能进「最近用户目标」。
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            transcript.write_text(
                "\n".join(
                    json.dumps(event)
                    for event in (
                        {
                            "type": "user",
                            "message": {
                                "content": '<skill name="x" location="l">模板</skill>\n\n帮我排查并修复内存泄漏'
                            },
                        },
                        {"type": "assistant", "message": {"content": "已定位并修复。"}},
                        {"type": "user", "message": {"content": "commit"}},
                        {"type": "assistant", "message": {"content": "已提交。"}},
                    )
                ),
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://memory.test",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            store.enqueue(self.profile(), "pi", "session-goal", str(root), transcript)
            job = store.queued(1)[0]
            # 整会话文本从 full 包重取：首条目标必须在，尽管它是 10 条窗口外的旧消息也能取到。
            user_texts, first_user, last_user, last_assistant, speakers = load_session_texts(job)
            self.assertEqual(first_user, "帮我排查并修复内存泄漏")
            self.assertEqual(last_user, "commit")
            self.assertEqual(last_assistant, "已提交。")

            client = HubClient(config)
            calls = []

            def fake_request(method, path, project_id, user_id, **kwargs):
                calls.append(kwargs.get("json_body") or {})
                return {"memory_id": "memory-1", "status": "pending"}

            client.request = fake_request
            client.ensure_memory(job, 1, "file-1", "修复内存泄漏")
            distilled = calls[0]["distilled_content"]
            self.assertIn("首个用户目标：帮我排查并修复内存泄漏", distilled)
            self.assertIn("最近用户目标：commit", distilled)
            self.assertIn("会话结果：已提交。", distilled)

            draft_path = pi_memory_draft_path(config, job)
            self.assertTrue(draft_path.is_file())
            draft = draft_path.read_text(encoding="utf-8")
            self.assertIn("## 首个用户目标（提取源", draft)
            self.assertIn("帮我排查并修复内存泄漏", draft)
            self.assertIn("## 实际提交 Hub 的 distilled_content", draft)

    def test_pi_memory_draft_is_complete_and_exists_before_hub_post(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            goal_tail = "GOAL_TAIL_MUST_REMAIN_LOCAL"
            result_tail = "RESULT_TAIL_MUST_REMAIN_LOCAL"
            long_goal = "用户目标" + ("甲" * 800) + goal_tail
            long_result = "会话结果" + ("乙" * 1500) + result_tail
            transcript.write_text(
                "\n".join(
                    json.dumps(event, ensure_ascii=False)
                    for event in (
                        {"type": "user", "message": {"content": long_goal}},
                        {"type": "assistant", "message": {"content": long_result}},
                    )
                ),
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://memory.test",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            store.enqueue(
                self.profile(), "pi", "session:with/windows-invalid", str(root), transcript,
                project_id="sample-project",
            )
            job = store.queued(1)[0]
            client = HubClient(config)
            observed = {}

            def fake_request(method, path, project_id, user_id, **kwargs):
                self.assertEqual(path, "/v1/memories")
                draft_path = pi_memory_draft_path(config, job)
                # 顺序门禁：request 被调用时，可读草稿必须已经完成原子落盘。
                self.assertTrue(draft_path.is_file())
                observed["draft"] = draft_path.read_text(encoding="utf-8")
                observed["outbound"] = kwargs["json_body"]["distilled_content"]
                return {"memory_id": "memory-1", "status": "pending"}

            client.request = fake_request
            result = client.ensure_memory(job, 3, "file-3", "长会话测试")

            self.assertEqual(result["memory_draft_path"], str(pi_memory_draft_path(config, job)))
            self.assertIn(goal_tail, observed["draft"])
            self.assertIn(result_tail, observed["draft"])
            self.assertNotIn(goal_tail, observed["outbound"])
            self.assertNotIn(result_tail, observed["outbound"])
            self.assertNotIn(":", pi_memory_draft_path(config, job).name)

            request_called = False

            def must_not_request(*args, **kwargs):
                nonlocal request_called
                request_called = True
                return {"memory_id": "unexpected", "status": "pending"}

            client.request = must_not_request
            with patch("memory_hook.write_pi_memory_draft", side_effect=OSError("disk full")):
                with self.assertRaisesRegex(OSError, "disk full"):
                    client.ensure_memory(job, 4, "file-4", "落盘失败门禁")
            self.assertFalse(request_called)

    def test_environment_without_profile_falls_back_to_legacy_default_user(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"MEMORY_HOOK_STATE_DIR": directory}, clear=True
        ):
            config = Config.from_environment(cwd=directory)
            # 未配置身份时统一归属默认用户 sun（旧数据兼容）。
            self.assertEqual(config.default_user_id, "sun")
            self.assertTrue(config.configured)
            self.assertEqual(config.identity_source, "legacy-default")

    def test_team_current_member_precedes_local_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            nested = project / "src" / "feature"
            team_dir = project / ".team"
            team_dir.mkdir(parents=True)
            nested.mkdir(parents=True)
            (team_dir / "settings.local.json").write_text(
                json.dumps({"currentMember": "team-user"}), encoding="utf-8"
            )
            state_dir = root / "state"
            save_client_profile(
                state_dir,
                UserProfile("profile-user", "Profile User", "Stored profile"),
            )
            with patch.dict(
                os.environ, {"MEMORY_HOOK_STATE_DIR": str(state_dir)}, clear=True
            ):
                config = Config.from_environment(cwd=str(nested))
            self.assertEqual(config.default_user_id, "team-user")
            self.assertEqual(config.identity_source, "team")
            # 指定 user_id 即视为就绪（多用户按 user_id 区分）。
            self.assertTrue(config.configured)

    def test_environment_user_precedes_team_current_member(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            team_dir = root / ".team"
            team_dir.mkdir()
            (team_dir / "settings.local.json").write_text(
                json.dumps({"currentMember": "team-user"}), encoding="utf-8"
            )
            environment = {
                "MEMORY_HOOK_STATE_DIR": str(root / "state"),
                "MEMORY_HUB_CLIENT_USER_ID": "environment-user",
            }
            with patch.dict(os.environ, environment, clear=True):
                config = Config.from_environment(cwd=str(root))
            self.assertEqual(config.default_user_id, "environment-user")
            self.assertEqual(config.identity_source, "environment")
            # 环境身份只携带 user_id；display_name/summary 仅来自本机 profile。
            self.assertEqual(config.display_name, "")
            self.assertEqual(config.profile_summary, "")
            self.assertTrue(config.configured)

    def test_team_current_member_reuses_matching_stored_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            team_dir = root / ".team"
            team_dir.mkdir()
            (team_dir / "settings.local.json").write_text(
                json.dumps({"currentMember": "team-user"}), encoding="utf-8"
            )
            state_dir = root / "state"
            save_client_profile(
                state_dir,
                UserProfile("team-user", "Team User", "Matching stored profile"),
            )
            with patch.dict(
                os.environ, {"MEMORY_HOOK_STATE_DIR": str(state_dir)}, clear=True
            ):
                config = Config.from_environment(cwd=str(root))
            self.assertEqual(config.identity_source, "team")
            self.assertEqual(config.display_name, "Team User")
            self.assertTrue(config.configured)

    def test_hook_cwd_team_member_precedes_profile_loaded_elsewhere(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            team_dir = root / ".team"
            team_dir.mkdir()
            (team_dir / "settings.local.json").write_text(
                json.dumps({"currentMember": "team-user"}), encoding="utf-8"
            )
            config = Config(
                hub_url="http://memory.test",
                default_user_id="profile-user",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=1,
                state_dir=root / "state",
                display_name="Profile User",
                profile_summary="Stored profile",
                identity_source="profile",
            )
            profile = request_user_profile(config, {"cwd": str(root)})
            self.assertEqual(profile.user_id, "team-user")
            # 未提供显示名/概要时回退为 user_id 本身。
            self.assertEqual(profile.display_name, "team-user")
            self.assertEqual(profile.summary, "")
            self.assertIn(
                "configure --user-id team-user", setup_reminder(config, profile)
            )

    def test_explicit_user_can_supply_a_complete_request_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                hub_url="http://memory.test",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=1,
                state_dir=Path(directory),
                display_name="User A",
                profile_summary="Default user",
            )
            profile = request_user_profile(
                config,
                explicit_user_id="user-b",
                explicit_display_name="User B",
                explicit_summary="Second request user",
            )
            self.assertEqual(
                profile, UserProfile("user-b", "User B", "Second request user")
            )

    def test_unconfigured_capture_stays_local_until_configured(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            transcript.write_text(
                json.dumps({"type": "user", "message": {"content": "remember"}}),
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://127.0.0.1:1",
                default_user_id=None,
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=0.1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            args = SimpleNamespace(
                user_id=None, source="codex", flush_limit=10, verbose=False
            )
            hook = {
                "session_id": "session-1",
                "transcript_path": str(transcript),
                "cwd": str(root),
            }
            with patch("sys.stdin", io.StringIO(json.dumps(hook))):
                self.assertEqual(command_capture(args, config, store), 0)
            self.assertEqual(store.status()["unconfigured_jobs"], 1)
            self.assertEqual(store.queued(10), [])
            self.assertEqual(
                flush_pending(store, config, 10),
                {"busy": False, "completed": 0, "failed": 0, "recovered": 0},
            )
            with store.connect() as connection:
                row = connection.execute("SELECT * FROM jobs").fetchone()
            self.assertEqual(row["user_id"], UNCONFIGURED_USER_ID)
            with gzip.open(row["snapshot_path"], "rt", encoding="utf-8") as stored:
                self.assertIsNone(json.load(stored)["user"])

    def test_capture_skips_when_skip_env_and_signature_match(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            transcript.write_text(
                json.dumps({"type": "user", "message": {"content": "You are the Skill extraction sub-agent. Extract skills."}}),
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://127.0.0.1:1",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=0.1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            args = SimpleNamespace(
                user_id=None, source="pi", flush_limit=10, verbose=False
            )
            hook = {"session_id": "session-1", "transcript_path": str(transcript), "cwd": str(root)}
            with patch.dict(os.environ, {"MEMORY_HUB_SKIP_CAPTURE": "1"}), patch(
                "sys.stdin", io.StringIO(json.dumps(hook))
            ):
                self.assertEqual(command_capture(args, config, store), 0)
            self.assertEqual(store.status()["counts"], {})
            self.assertEqual(store.status()["unconfigured_jobs"], 0)

    def test_capture_skips_when_skip_env_and_headless_sdk_signature(self):
        # headless SDK 签名（entrypoint=sdk-cli）+ SKIP_CAPTURE=1 → 跳过。
        # 覆盖 skill-creator run_eval.py 批量 claude -p 触发率评估的归档漏洞。
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            transcript.write_text(
                json.dumps({"type": "queue-operation", "operation": "enqueue"})
                + "\n"
                + json.dumps(
                    {
                        "type": "user",
                        "entrypoint": "sdk-cli",
                        "message": {"content": "今天上班路上花了多长时间"},
                    }
                ),
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://127.0.0.1:1",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=0.1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            args = SimpleNamespace(
                user_id=None, source="claude", flush_limit=10, verbose=False
            )
            hook = {"session_id": "session-1", "transcript_path": str(transcript), "cwd": str(root)}
            with patch.dict(os.environ, {"MEMORY_HUB_SKIP_CAPTURE": "1"}), patch(
                "sys.stdin", io.StringIO(json.dumps(hook))
            ):
                self.assertEqual(command_capture(args, config, store), 0)
            self.assertEqual(store.status()["counts"], {})
            self.assertEqual(store.status()["unconfigured_jobs"], 0)

    def test_capture_keeps_headless_sdk_session_without_skip_env(self):
        # 仅有 sdk-cli 签名但没有 env opt-in → 不跳过（可能是手工 claude -p
        # 真实任务），照常归档。
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            transcript.write_text(
                json.dumps(
                    {
                        "type": "user",
                        "entrypoint": "sdk-cli",
                        "message": {"content": "帮我查一下通勤"},
                    }
                ),
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://127.0.0.1:1",
                default_user_id=None,
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=0.1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            args = SimpleNamespace(
                user_id=None, source="claude", flush_limit=10, verbose=False
            )
            hook = {"session_id": "session-1", "transcript_path": str(transcript), "cwd": str(root)}
            with patch("sys.stdin", io.StringIO(json.dumps(hook))):
                with patch.dict(os.environ) as env:
                    env.pop("MEMORY_HUB_SKIP_CAPTURE", None)
                    self.assertEqual(command_capture(args, config, store), 0)
            self.assertEqual(store.status()["unconfigured_jobs"], 1)

    def test_capture_keeps_interactive_cli_session_even_with_skip_env(self):
        # 2026-08-25 防误杀语义保持：交互式主 session（entrypoint=cli）即使进程
        # 继承了 SKIP_CAPTURE=1 也不跳过。
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            transcript.write_text(
                json.dumps(
                    {
                        "type": "user",
                        "entrypoint": "cli",
                        "message": {"content": "真实交互提问"},
                    }
                ),
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://127.0.0.1:1",
                default_user_id=None,
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=0.1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            args = SimpleNamespace(
                user_id=None, source="claude", flush_limit=10, verbose=False
            )
            hook = {"session_id": "session-1", "transcript_path": str(transcript), "cwd": str(root)}
            with patch.dict(os.environ, {"MEMORY_HUB_SKIP_CAPTURE": "1"}), patch(
                "sys.stdin", io.StringIO(json.dumps(hook))
            ):
                self.assertEqual(command_capture(args, config, store), 0)
            self.assertEqual(store.status()["unconfigured_jobs"], 1)

    def test_capture_skips_extraction_subsession_transcript(self):
        # env 标记失效时的兜底：首条 user 消息以 extraction 签名开头 → 跳过。
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            transcript.write_text(
                json.dumps(
                    {
                        "type": "user",
                        "message": {
                            "content": "You are the Skill extraction sub-agent. Analyze the ~5 messages above."
                        },
                    }
                )
                + "\n"
                + json.dumps(
                    {"type": "assistant", "message": {"content": "done"}}
                ),
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://127.0.0.1:1",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=0.1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            args = SimpleNamespace(
                user_id=None, source="pi", flush_limit=10, verbose=False
            )
            hook = {
                "session_id": "session-1",
                "transcript_path": str(transcript),
                "cwd": str(root),
            }
            with patch("sys.stdin", io.StringIO(json.dumps(hook))):
                with patch.dict(os.environ) as env:
                    env.pop("MEMORY_HUB_SKIP_CAPTURE", None)
                    self.assertEqual(command_capture(args, config, store), 0)
            self.assertEqual(store.status()["counts"], {})
            self.assertEqual(store.status()["unconfigured_jobs"], 0)

    def test_capture_keeps_session_that_only_quotes_extraction_prompt(self):
        # 首条消息是真实提问、后续消息才出现签名（如开发 auto-skill 本身的会话）
        # → 不属于 extraction 子 session，必须正常归档。
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            transcript.write_text(
                json.dumps(
                    {"type": "user", "message": {"content": "优化 extractPrompt.ts"}}
                )
                + "\n"
                + json.dumps(
                    {
                        "type": "assistant",
                        "message": {
                            "content": "首行是 You are the Skill extraction sub-agent. ..."
                        },
                    }
                ),
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://127.0.0.1:1",
                default_user_id=None,
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=0.1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            args = SimpleNamespace(
                user_id=None, source="pi", flush_limit=10, verbose=False
            )
            hook = {
                "session_id": "session-1",
                "transcript_path": str(transcript),
                "cwd": str(root),
            }
            with patch("sys.stdin", io.StringIO(json.dumps(hook))):
                with patch.dict(os.environ) as env:
                    env.pop("MEMORY_HUB_SKIP_CAPTURE", None)
                    self.assertEqual(command_capture(args, config, store), 0)
            self.assertEqual(store.status()["unconfigured_jobs"], 1)

    def test_capture_skips_stop_with_interrupted_tail(self):
        # Esc 中断触发的 Stop：transcript 尾部最新消息是中断标记（其后还可能有
        # file-history-snapshot 等非消息记录）→ 不入队不上传。
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            transcript.write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "type": "user",
                                "message": {
                                    "role": "user",
                                    "content": [{"type": "text", "text": "做点什么"}],
                                },
                            }
                        ),
                        json.dumps(
                            {
                                "type": "assistant",
                                "message": {
                                    "role": "assistant",
                                    "content": [{"type": "text", "text": "半成品输出"}],
                                },
                            }
                        ),
                        json.dumps(
                            {
                                "type": "user",
                                "message": {
                                    "role": "user",
                                    "content": [
                                        {"type": "text", "text": "[Request interrupted by user]"}
                                    ],
                                },
                            }
                        ),
                        json.dumps({"type": "file-history-snapshot", "messageId": "x"}),
                    ]
                ),
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://127.0.0.1:1",
                default_user_id=None,
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=0.1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            args = SimpleNamespace(
                user_id=None, source="claude", flush_limit=10, verbose=False
            )
            hook = {
                "hook_event_name": "Stop",
                "session_id": "session-1",
                "transcript_path": str(transcript),
                "cwd": str(root),
            }
            with patch("sys.stdin", io.StringIO(json.dumps(hook))):
                with patch.dict(os.environ) as env:
                    env.pop("MEMORY_HUB_SKIP_CAPTURE", None)
                    self.assertEqual(command_capture(args, config, store), 0)
            self.assertEqual(store.status()["counts"], {})
            self.assertEqual(store.status()["unconfigured_jobs"], 0)

    def test_capture_session_end_archives_despite_interrupted_tail(self):
        # 同样的中断尾部，但由 SessionEnd 触发 → 最终快照必须归档（幂等），不跳过。
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            transcript.write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "type": "user",
                                "message": {
                                    "role": "user",
                                    "content": [{"type": "text", "text": "做点什么"}],
                                },
                            }
                        ),
                        json.dumps(
                            {
                                "type": "user",
                                "message": {
                                    "role": "user",
                                    "content": [
                                        {"type": "text", "text": "[Request interrupted by user]"}
                                    ],
                                },
                            }
                        ),
                    ]
                ),
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://127.0.0.1:1",
                default_user_id=None,
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=0.1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            args = SimpleNamespace(
                user_id=None, source="claude", flush_limit=10, verbose=False
            )
            hook = {
                "hook_event_name": "SessionEnd",
                "session_id": "session-1",
                "transcript_path": str(transcript),
                "cwd": str(root),
            }
            with patch("sys.stdin", io.StringIO(json.dumps(hook))):
                with patch.dict(os.environ) as env:
                    env.pop("MEMORY_HUB_SKIP_CAPTURE", None)
                    self.assertEqual(command_capture(args, config, store), 0)
            self.assertEqual(store.status()["unconfigured_jobs"], 1)

    def test_capture_stop_with_normal_tail_still_captures(self):
        # Stop 事件但尾部是正常 assistant 消息 → 不受影响，正常入队。
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            transcript.write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "type": "user",
                                "message": {
                                    "role": "user",
                                    "content": [{"type": "text", "text": "提问"}],
                                },
                            }
                        ),
                        json.dumps(
                            {
                                "type": "assistant",
                                "message": {
                                    "role": "assistant",
                                    "content": [{"type": "text", "text": "完整回答"}],
                                },
                            }
                        ),
                    ]
                ),
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://127.0.0.1:1",
                default_user_id=None,
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=0.1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            args = SimpleNamespace(
                user_id=None, source="claude", flush_limit=10, verbose=False
            )
            hook = {
                "hook_event_name": "Stop",
                "session_id": "session-1",
                "transcript_path": str(transcript),
                "cwd": str(root),
            }
            with patch("sys.stdin", io.StringIO(json.dumps(hook))):
                with patch.dict(os.environ) as env:
                    env.pop("MEMORY_HUB_SKIP_CAPTURE", None)
                    self.assertEqual(command_capture(args, config, store), 0)
            self.assertEqual(store.status()["unconfigured_jobs"], 1)

    def test_transcript_tail_interrupted_marker_variants(self):
        # 标记变体（for tool use）/ 尾部无消息 / 文件缺失 的 fail-open 行为。
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            variant = root / "variant.jsonl"
            variant.write_text(
                json.dumps(
                    {
                        "type": "user",
                        "message": {
                            "role": "user",
                            "content": [
                                {
                                    "type": "text",
                                    "text": "[Request interrupted by user for tool use]",
                                }
                            ],
                        },
                    }
                ),
                encoding="utf-8",
            )
            self.assertTrue(transcript_tail_interrupted(variant))
            empty = root / "empty.jsonl"
            empty.write_text("{\n", encoding="utf-8")
            self.assertFalse(transcript_tail_interrupted(empty))
            self.assertFalse(transcript_tail_interrupted(root / "missing.jsonl"))

    def test_configure_persists_profile_and_claims_local_jobs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            transcript.write_text(
                json.dumps({"type": "user", "message": {"content": "remember"}}),
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://memory.test",
                default_user_id=None,
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            store.enqueue(
                UserProfile(UNCONFIGURED_USER_ID),
                "codex",
                "session-1",
                str(root),
                transcript,
            )
            args = SimpleNamespace(
                user_id="jane-123",
                display_name="Jane Smith",
                summary="Prefers concise technical answers",
                flush_limit=0,
            )
            stdout = io.StringIO()
            with patch("sys.stdout", stdout):
                self.assertEqual(command_configure(args, config), 0)
            output = json.loads(stdout.getvalue())
            self.assertTrue(output["configured"])
            self.assertEqual(output["assigned_jobs"], 1)
            profile_path = Path(output["profile_path"])
            self.assertEqual(stat.S_IMODE(profile_path.stat().st_mode), 0o600)
            with patch.dict(
                os.environ, {"MEMORY_HOOK_STATE_DIR": str(config.state_dir)}, clear=True
            ):
                reloaded = Config.from_environment(cwd=str(root))
            self.assertTrue(reloaded.configured)
            self.assertEqual(reloaded.default_user_id, "jane-123")
            self.assertEqual(reloaded.display_name, "Jane Smith")
            claimed = StateStore(reloaded).queued(10)
            self.assertEqual(len(claimed), 1)
            self.assertEqual(claimed[0]["user_id"], "jane-123")


    def test_capture_no_flush_json_strict_contract(self):
        # --no-flush --json：只入队不触网（hub 不可达也秒回 0），stdout 恒为一行
        # 机器可读结果；同内容重复 capture → already_present。
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            transcript.write_text(
                json.dumps({"type": "user", "message": {"content": "remember"}})
                + "\n",
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://127.0.0.1:1",  # 不可达：若误 flush 会慢/失败
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=0.1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            args = SimpleNamespace(
                user_id=None, source="pi", flush_limit=10, verbose=False,
                no_flush=True, json=True,
            )
            hook = {
                "hook_event_name": "SessionEnd",
                "session_id": "session-1",
                "transcript_path": str(transcript),
                "cwd": str(root),
            }
            stdin = io.StringIO(json.dumps(hook))
            stdout = io.StringIO()
            with patch("sys.stdin", stdin), patch("sys.stdout", stdout):
                self.assertEqual(command_capture(args, config, store), 0)
            first = json.loads(stdout.getvalue())
            self.assertEqual(first["result"], "enqueued")
            self.assertTrue(first["job_id"])
            self.assertTrue(first["sha256"])
            self.assertNotIn("flush", first)
            self.assertEqual(store.status()["counts"], {"queued": 1})

            stdin.seek(0)
            stdout = io.StringIO()
            with patch("sys.stdin", stdin), patch("sys.stdout", stdout):
                self.assertEqual(command_capture(args, config, store), 0)
            second = json.loads(stdout.getvalue())
            self.assertEqual(second["result"], "already_present")
            self.assertEqual(store.status()["counts"], {"queued": 1})

            # 异常契约：enqueue 抛错 → exit 1 + result=error（不再静默 exit 0）。
            def boom(*_args, **_kwargs):
                raise RuntimeError("disk full")

            transcript.write_text(
                transcript.read_text(encoding="utf-8")
                + json.dumps({"type": "user", "message": {"content": "more"}}) + "\n",
                encoding="utf-8",
            )
            stdin.seek(0)
            stdout = io.StringIO()
            with patch("sys.stdin", stdin), patch("sys.stdout", stdout), patch.object(
                store, "enqueue", boom
            ):
                self.assertEqual(command_capture(args, config, store), 1)
            self.assertEqual(json.loads(stdout.getvalue())["result"], "error")

    def test_capture_json_reports_skip_reasons(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            root = Path(directory)
            config = Config(
                hub_url="http://127.0.0.1:1",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=0.1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            args = SimpleNamespace(
                user_id=None, source="pi", flush_limit=10, verbose=False,
                no_flush=True, json=True,
            )

            def run(hook):
                stdout = io.StringIO()
                with patch("sys.stdin", io.StringIO(json.dumps(hook))), patch(
                    "sys.stdout", stdout
                ):
                    code = command_capture(args, config, store)
                return code, json.loads(stdout.getvalue())

            code, payload = run({"session_id": "s", "cwd": str(root)})
            self.assertEqual((code, payload["result"]), (0, "skipped_no_fields"))
            code, payload = run(
                {
                    "session_id": "s",
                    "transcript_path": str(root / "missing.jsonl"),
                    "cwd": str(root),
                }
            )
            self.assertEqual((code, payload["result"]), (0, "skipped_missing_file"))
            extraction = root / "extraction.jsonl"
            extraction.write_text(
                json.dumps(
                    {
                        "type": "user",
                        "message": {
                            "content": "You are the Skill extraction sub-agent. go"
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            code, payload = run(
                {
                    "session_id": "s",
                    "transcript_path": str(extraction),
                    "cwd": str(root),
                }
            )
            self.assertEqual((code, payload["result"]), (0, "skipped_extraction"))
            self.assertEqual(store.status()["counts"], {})

    def test_concurrent_enqueue_lock_prevents_reverse_supersede(self):
        # 并发回归（评审 C2）：A 持锁读到 v1 后停在构建阶段，transcript 长到 v2，
        # B 再 capture。有锁：B 等 A 完成后读到 v2 → 最终 queued 是 v2；
        # 无锁：A 后提交会把 B 的 v2 反向 supersede 并删对象（应失败）。
        import threading
        import time as _time

        import memory_hook

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            transcript.write_text(
                json.dumps({"type": "user", "message": {"content": "turn-1"}}) + "\n",
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://127.0.0.1:1",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=0.1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            args = SimpleNamespace(
                user_id=None, source="pi", flush_limit=0, verbose=False,
                no_flush=True, json=False,
            )
            hook = {
                "hook_event_name": "SessionEnd",
                "session_id": "s-1",
                "transcript_path": str(transcript),
                "cwd": str(root),
            }
            original_build = memory_hook.build_full_package
            first_entered = threading.Event()
            release_first = threading.Event()
            stalled: list = []

            def stalling_build(*f_args, **f_kwargs):
                if not stalled:
                    stalled.append(True)
                    first_entered.set()
                    release_first.wait(10)
                return original_build(*f_args, **f_kwargs)

            def capture():
                with patch("sys.stdin", io.StringIO(json.dumps(hook))):
                    command_capture(args, config, store)

            with patch.object(memory_hook, "build_full_package", stalling_build):
                thread_a = threading.Thread(target=capture)
                thread_a.start()
                self.assertTrue(first_entered.wait(5))
                transcript.write_text(
                    transcript.read_text(encoding="utf-8")
                    + json.dumps({"type": "user", "message": {"content": "turn-2"}})
                    + "\n",
                    encoding="utf-8",
                )
                thread_b = threading.Thread(target=capture)
                thread_b.start()
                _time.sleep(0.5)  # B 应阻塞在 enqueue 锁上
                release_first.set()
                thread_a.join(10)
                thread_b.join(10)
            self.assertFalse(thread_a.is_alive())
            self.assertFalse(thread_b.is_alive())
            rows = store.queued(10)
            self.assertEqual(len(rows), 1)
            with gzip.open(rows[0]["full_path"], "rt", encoding="utf-8") as stored:
                events = json.load(stored)["events"]
            self.assertEqual(
                len(events), 2, "最终 queued 必须是较新的 v2 快照（含 turn-2）"
            )

    def test_flush_claim_preserves_uploading_objects_under_concurrent_enqueue(self):
        # 评审 M4：uploading 的 job 在上传期间不得被并发 enqueue 的 supersede 删对象。
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            transcript.write_text(
                json.dumps({"type": "user", "message": {"content": "turn-1"}}) + "\n",
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://127.0.0.1:1",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=0.1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            store.enqueue(self.profile(), "pi", "s-1", str(root), transcript)
            claimed = store.claim_for_upload(10)
            self.assertEqual(len(claimed), 1)
            snapshot_path = claimed[0]["snapshot_path"]
            full_path = claimed[0]["full_path"]
            # 上传进行中，同 session 新快照入队：supersede 只碰 queued
            transcript.write_text(
                transcript.read_text(encoding="utf-8")
                + json.dumps({"type": "user", "message": {"content": "turn-2"}})
                + "\n",
                encoding="utf-8",
            )
            store.enqueue(self.profile(), "pi", "s-1", str(root), transcript)
            self.assertTrue(Path(snapshot_path).is_file())
            self.assertTrue(Path(full_path).is_file())
            self.assertEqual(
                store.status()["counts"], {"queued": 1, "uploading": 1}
            )
            store.complete(
                claimed[0]["job_id"], {"version": 1, "memory_id": "m-1"}
            )
            self.assertEqual(
                store.status()["counts"], {"completed": 1, "queued": 1}
            )
            self.assertFalse(Path(snapshot_path).exists())

    def test_stale_uploading_recovers_and_stale_complete_cannot_resurrect(self):
        # 崩溃回收：uploading 超租约 → queued 并可被重新认领；
        # 回收后被 supersede 的行不得被陈旧写者的 complete 复活。
        import time as _time

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            transcript.write_text(
                json.dumps({"type": "user", "message": {"content": "turn-1"}}) + "\n",
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://127.0.0.1:1",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=0.1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            store.enqueue(self.profile(), "pi", "s-1", str(root), transcript)
            job = store.queued(10)[0]
            claimed = store.claim_for_upload(10)
            self.assertEqual([row["job_id"] for row in claimed], [job["job_id"]])
            # 模拟持锁进程崩溃：updated_at 拨到租约之前
            with store.connect() as connection:
                connection.execute(
                    "UPDATE jobs SET updated_at=? WHERE job_id=?",
                    (_time.time() - 3600, job["job_id"]),
                )
            reclaimed = store.claim_for_upload(10)
            self.assertEqual([row["job_id"] for row in reclaimed], [job["job_id"]])
            # 复活防护：回收为 queued 后被新快照 supersede → complete 不再生效
            with store.connect() as connection:
                connection.execute(
                    "UPDATE jobs SET state='queued' WHERE job_id=?", (job["job_id"],)
                )
            transcript.write_text(
                transcript.read_text(encoding="utf-8")
                + json.dumps({"type": "user", "message": {"content": "turn-2"}})
                + "\n",
                encoding="utf-8",
            )
            store.enqueue(self.profile(), "pi", "s-1", str(root), transcript)
            store.complete(job["job_id"], {"version": 9, "memory_id": "m-x"})
            with store.connect() as connection:
                row = connection.execute(
                    "SELECT state, remote_version FROM jobs WHERE job_id=?",
                    (job["job_id"],),
                ).fetchone()
            self.assertEqual(row["state"], "superseded")
            self.assertIsNone(row["remote_version"])

    def test_fail_returns_job_to_queued_for_retry(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            transcript.write_text(
                json.dumps({"type": "user", "message": {"content": "turn-1"}}) + "\n",
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://127.0.0.1:1",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=0.1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            store.enqueue(self.profile(), "pi", "s-1", str(root), transcript)
            job = store.claim_for_upload(10)[0]
            store.fail(job["job_id"], Exception("boom"))
            self.assertEqual(store.status()["counts"], {"queued": 1})
            self.assertEqual(store.queued(10)[0]["attempts"], 1)

    def test_flush_recovers_fresh_claims_from_crashed_flush(self):
        # 评审修复：flush 进程刚认领（updated_at 很新）就崩溃，租约回收等 10 分钟；
        # flush.lock 在手即证明无其他 flush 存活 → 全量回收 uploading 后重新认领。
        import memory_hook

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            transcript.write_text(
                json.dumps({"type": "user", "message": {"content": "turn"}}) + "\n",
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://127.0.0.1:1",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=0.1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            store.enqueue(self.profile(), "pi", "s-1", str(root), transcript)
            store.enqueue(self.profile(), "pi", "s-2", str(root), transcript)
            # 模拟崩溃：认领后进程死亡，updated_at 新鲜（租约回收不会碰）
            claimed = store.claim_for_upload(10)
            self.assertEqual(len(claimed), 2)
            self.assertEqual(store.status()["counts"], {"uploading": 2})
            attempts = []

            def boom(_client, job):
                attempts.append(job["job_id"])
                # Hub 整体不可达（全局错误）才中断本轮；job 级错误见下方退避用例。
                raise HubError("hub still down", error_code="NETWORK_ERROR")

            with patch.object(memory_hook.HubClient, "upload_job", boom):
                result = flush_pending(store, config, 10)
            # 回收 2 个；重新认领后第 1 个上传失败即 break，未处理的归还 queued
            self.assertEqual(result["recovered"], 2)
            self.assertEqual(len(attempts), 1)
            self.assertEqual(store.status()["counts"], {"queued": 2})

    def test_flush_releases_unvisited_claims_on_failure(self):
        # 批量认领后首个上传失败即 break：未处理的认领必须归还 queued，
        # 不得留在 uploading 吃满整个租约（对后续 flush / supersede 不可见）。
        import memory_hook

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            root = Path(directory)
            transcript = root / "session.jsonl"
            transcript.write_text(
                json.dumps({"type": "user", "message": {"content": "turn"}}) + "\n",
                encoding="utf-8",
            )
            config = Config(
                hub_url="http://127.0.0.1:1",
                default_user_id="user-a",
                agent_id="test-agent",
                archive_project_id="agent-history",
                api_key=None,
                timeout_seconds=0.1,
                state_dir=root / "state",
            )
            store = StateStore(config)
            store.enqueue(self.profile(), "pi", "s-1", str(root), transcript)
            store.enqueue(self.profile(), "pi", "s-2", str(root), transcript)

            def boom(_client, _job):
                raise HubError("hub down", error_code="NETWORK_ERROR")

            with patch.object(memory_hook.HubClient, "upload_job", boom):
                result = flush_pending(store, config, 10)
            self.assertEqual(result["failed"], 1)
            self.assertEqual(store.status()["counts"], {"queued": 2})

    def _spool_sessions(self, root, sessions):
        config = Config(
            hub_url="http://127.0.0.1:1",
            default_user_id="user-a",
            agent_id="test-agent",
            archive_project_id="agent-history",
            api_key=None,
            timeout_seconds=0.1,
            state_dir=root / "state",
        )
        store = StateStore(config)
        for session in sessions:
            transcript = root / f"{session}.jsonl"
            transcript.write_text(
                json.dumps({"type": "user", "message": {"content": f"turn {session}"}}) + "\n",
                encoding="utf-8",
            )
            store.enqueue(self.profile(), "pi", session, str(root), transcript)
        return config, store

    def test_job_specific_upload_failure_backs_off_without_blocking_queue(self):
        # 队头阻塞修复：403 这类只与该 job 有关的错误只让它自己退避，后面的会话照常上传；
        # 退避期内后续 flush 不再认领它，到期后才重试。
        import memory_hook

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            config, store = self._spool_sessions(Path(directory), ["s-1", "s-2"])
            attempts = []

            def upload(_client, job):
                attempts.append(job["source_session_id"])
                if job["source_session_id"] == "s-1":
                    raise HubError("HTTP 403: owned by another scope", status_code=403,
                                   error_code="FORBIDDEN")
                return {"status": "captured", "version": 1}

            with patch.object(memory_hook.HubClient, "upload_job", upload):
                first = flush_pending(store, config, 10)
                second = flush_pending(store, config, 10)
                self.assertEqual(attempts, ["s-1", "s-2"])
                self.assertEqual((first["completed"], first["failed"]), (1, 1))
                self.assertEqual((second["completed"], second["failed"]), (0, 0))
                status = store.status()
                self.assertEqual(status["counts"], {"queued": 1, "completed": 1})
                self.assertEqual(status["queue_health"]["backoff_count"], 1)
                self.assertGreater(status["queue_health"]["next_retry_in_seconds"], 0)
                with store.connect() as connection:
                    connection.execute("UPDATE jobs SET next_attempt_at = 1 WHERE state = 'queued'")
                flush_pending(store, config, 10)
            self.assertEqual(attempts, ["s-1", "s-2", "s-1"])
            self.assertEqual(store.queued(10)[0]["attempts"], 2)

    def test_missing_snapshot_object_goes_terminal_instead_of_retrying(self):
        import memory_hook

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            config, store = self._spool_sessions(Path(directory), ["s-1", "s-2"])
            attempts = []

            def upload(_client, job):
                attempts.append(job["source_session_id"])
                if job["source_session_id"] == "s-1":
                    raise memory_hook.SpoolObjectMissing("queued snapshot file is missing")
                return {"status": "captured", "version": 1}

            with patch.object(memory_hook.HubClient, "upload_job", upload):
                flush_pending(store, config, 10)
                flush_pending(store, config, 10)
            self.assertEqual(attempts, ["s-1", "s-2"])
            status = store.status()
            self.assertEqual(status["counts"], {"failed": 1, "completed": 1})
            self.assertEqual(status["terminal_failed"]["count"], 1)
            self.assertIn("snapshot file is missing", status["terminal_failed"]["latest_error"])

    def test_failed_old_snapshot_is_superseded_by_newer_job_of_same_session(self):
        # 旧快照上传失败时同会话已有更新的 job：旧 job 直接 superseded，
        # 否则退避后它会排在新快照之后上传、把会话最新版本回退成旧内容。
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            root = Path(directory)
            config, store = self._spool_sessions(root, ["s-1"])
            old = store.claim_for_upload(10)[0]
            (root / "s-1.jsonl").write_text(
                json.dumps({"type": "user", "message": {"content": "turn s-1"}}) + "\n"
                + json.dumps({"type": "user", "message": {"content": "turn s-1 again"}}) + "\n",
                encoding="utf-8",
            )
            store.enqueue(self.profile(), "pi", "s-1", str(root), root / "s-1.jsonl")
            store.fail(old["job_id"], HubError("HTTP 422", status_code=422), retry_after=30)
            self.assertEqual(store.status()["counts"], {"superseded": 1, "queued": 1})
            with store.connect() as connection:
                row = connection.execute(
                    "SELECT state, snapshot_path, next_attempt_at FROM jobs WHERE job_id = ?",
                    (old["job_id"],),
                ).fetchone()
            self.assertEqual(tuple(row), ("superseded", None, None))
            self.assertFalse(Path(old["snapshot_path"]).exists())

    def _chat_hub_capture(self, speaker_block: str, env_disable: bool = False):
        """chat-hub 会话 capture：返回 (job row, cwd project 应保留的标记)。"""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        cwd_dir = root / "obsidianvault"
        cwd_dir.mkdir()
        transcript = root / "session.jsonl"
        body = (
            "[weixin dm from o9cq80wxWQVTTdH0L4BQ0nSh4Sts@im.wechat]\n"
            + speaker_block
            + "给我出3道数学题"
        )
        transcript.write_text(
            json.dumps(
                {
                    "type": "message",
                    "message": {"role": "user", "content": [{"type": "text", "text": body}]},
                },
                ensure_ascii=False,
            )
            + "\n"
            + json.dumps(
                {
                    "type": "message",
                    "message": {"role": "assistant", "content": [{"type": "text", "text": "好呀"}]},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        config = Config(
            hub_url="http://127.0.0.1:1",
            default_user_id="sunlaibing",
            agent_id="test-agent",
            archive_project_id="agent-history",
            api_key=None,
            timeout_seconds=0.1,
            state_dir=root / "state",
        )
        store = StateStore(config)
        args = SimpleNamespace(
            user_id=None, source="pi", flush_limit=0, verbose=False,
            display_name=None, summary=None, no_flush=True, json=True,
        )
        hook = {
            "session_id": "session-hub-1",
            "transcript_path": str(transcript),
            "cwd": str(cwd_dir),
            "hook_event_name": "SessionEnd",
        }
        env = {"MEMORY_HUB_CHAT_HUB_PROJECT_ROUTING": "0"} if env_disable else {}
        with patch.dict(os.environ, env), patch("sys.stdin", io.StringIO(json.dumps(hook))):
            self.assertEqual(command_capture(args, config, store), 0)
        with store.connect() as connection:
            row = connection.execute("SELECT * FROM jobs").fetchone()
        return row

    def test_capture_routes_single_non_owner_chat_hub_session_to_speaker_project(self):
        row = self._chat_hub_capture(
            '[chat-hub 可信逻辑说话人]\nprofile_id: "xiaoyingtao"\ndisplay_name: "小樱桃"\n'
            "resolved_by: voice (0.8)\n[/chat-hub 可信逻辑说话人]\n"
        )
        self.assertIsNotNone(row)
        self.assertEqual(row["project_id"], "xiaoyingtao")

    def test_capture_chat_hub_owner_session_keeps_cwd_project(self):
        row = self._chat_hub_capture(
            '[chat-hub 可信逻辑说话人]\nprofile_id: "sunlaibing"\ndisplay_name: "孙来兵"\n'
            "resolved_by: manual\n[/chat-hub 可信逻辑说话人]\n"
        )
        self.assertEqual(row["project_id"], "obsidianvault")

    def test_capture_chat_hub_routing_disabled_by_env(self):
        row = self._chat_hub_capture(
            '[chat-hub 可信逻辑说话人]\nprofile_id: "xiaoyingtao"\ndisplay_name: "小樱桃"\n'
            "resolved_by: voice (0.8)\n[/chat-hub 可信逻辑说话人]\n",
            env_disable=True,
        )
        self.assertEqual(row["project_id"], "obsidianvault")


if __name__ == "__main__":
    unittest.main()

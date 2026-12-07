import gzip
import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import memory_hook
import sweep_missed_sessions
import upload_sessions
from session_messages import (
    extract_session_pairs,
    extract_worker_done_summary,
    file_uri_to_path,
    lookup_antigravity_conversation_meta,
    strip_antigravity_user_request,
)


def _create_agy_fixture(
    root: Path,
    conv_id: str,
    workspace_uri: str = "file:///Users/test/workspace/demo-repo",
    title: str = "Demo Title",
    parent_id: str = "",
    nesting_depth: int = 0,
) -> tuple[Path, Path]:
    agy_dir = root / ".gemini" / "antigravity"
    logs_dir = agy_dir / "brain" / conv_id / ".system_generated" / "logs"
    chunks_dir = logs_dir / "chunks" / "transcript_full"
    chunks_dir.mkdir(parents=True, exist_ok=True)
    db_path = agy_dir / "conversation_summaries.db"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS conversation_summaries ("
            "conversation_id TEXT PRIMARY KEY, title TEXT, workspace_uris TEXT, "
            "project_id TEXT, parent_conversation_id TEXT, nesting_depth INTEGER)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?)",
            (conv_id, title, json.dumps([workspace_uri]), "proj-1", parent_id, nesting_depth),
        )
        conn.commit()
    finally:
        conn.close()

    compact = logs_dir / "transcript.jsonl"
    full = logs_dir / "transcript_full.jsonl"
    chunk = chunks_dir / "00000000.jsonl"
    compact_records = [
        {
            "step_index": 0,
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "created_at": "2026-12-07T14:57:26Z",
            "content": "<USER_REQUEST>\ntruncated...\n</USER_REQUEST>\n<ADDITIONAL_METADATA>now</ADDITIONAL_METADATA>",
            "truncated_fields": ["content"],
        }
    ]
    full_records = [
        {
            "step_index": 0,
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "created_at": "2026-12-07T14:57:26Z",
            "content": "<USER_REQUEST>\n排查 memory-hub Antigravity 会话上传失败问题\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nThe current local time is: 2026-12-07T22:57:26+08:00.\n</ADDITIONAL_METADATA>",
        },
        {
            "step_index": 1,
            "source": "SYSTEM_SDK",
            "type": "SYSTEM_MESSAGE",
            "created_at": "2026-12-07T14:57:28Z",
            "content": "<SYSTEM_MESSAGE>PreInvocation recall</SYSTEM_MESSAGE>",
        },
        {
            "step_index": 2,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "created_at": "2026-12-07T14:57:43Z",
            "model": "gemini-4-carbon-high",
            "input_tokens": 12000,
            "cache_read_tokens": 4000,
            "output_tokens": 350,
            "thinking": "Inspecting source_format_for...",
            "tool_calls": [
                {
                    "name": "run_command",
                    "args": {
                        "CommandLine": "orca orchestration send --type worker_done --subject Done --body '修复了 antigravity-jsonl 格式标识与 object_name 碰撞，验证通过'"
                    },
                }
            ],
        },
        {
            "step_index": 3,
            "source": "MODEL",
            "type": "GENERIC",
            "created_at": "2026-12-07T14:57:45Z",
            "content": "Command exited with code 0.\n\nCommand output:\nok\n",
        },
        {
            "step_index": 4,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "created_at": "2026-12-07T14:57:50Z",
            "model": "gemini-4-carbon-high",
            "input_tokens": 500,
            "cache_read_tokens": 16000,
            "output_tokens": 80,
            "content": "已完成修复。",
        },
    ]
    compact.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in compact_records) + "\n", encoding="utf-8")
    full.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in full_records) + "\n", encoding="utf-8")
    chunk.write_text(full.read_text(encoding="utf-8"), encoding="utf-8")
    return compact, full


class AntigravitySupportTest(unittest.TestCase):
    def test_strip_user_request_and_extract_pairs_and_worker_done(self):
        raw = "<USER_REQUEST>\n你好，修一下 bug\n</USER_REQUEST>\n<ADDITIONAL_METADATA>x</ADDITIONAL_METADATA>"
        self.assertEqual(strip_antigravity_user_request(raw), "你好，修一下 bug")
        self.assertEqual(file_uri_to_path("file:///D:/work/MainDev"), os.path.normpath("D:/work/MainDev"))
        with tempfile.TemporaryDirectory() as tmp:
            _, full = _create_agy_fixture(Path(tmp), "5211783a-b2ef-4aee-8ae0-c57ea9fb8ec7")
            events = [json.loads(line) for line in full.read_text(encoding="utf-8").splitlines()]
            pairs = extract_session_pairs(events, source="antigravity")
            self.assertEqual(
                pairs,
                [
                    ("user", "排查 memory-hub Antigravity 会话上传失败问题"),
                    ("assistant", "已完成修复。"),
                ],
            )
            summary = extract_worker_done_summary(events)
            self.assertIn("antigravity-jsonl", summary)
            meta = lookup_antigravity_conversation_meta(full)
            self.assertEqual(meta["cwd"], os.path.normpath("/Users/test/workspace/demo-repo"))
            self.assertEqual(meta["title"], "Demo Title")
            self.assertFalse(meta["is_subagent"])

    def test_memory_hook_capture_upgrades_to_full_and_prevents_object_name_collision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            conv_id = "5211783a-b2ef-4aee-8ae0-c57ea9fb8ec7"
            compact, full = _create_agy_fixture(root, conv_id)
            config = memory_hook.Config(
                hub_url="http://127.0.0.1:9",
                default_user_id="sun",
                agent_id="antigravity",
                archive_project_id="agent-history",
                api_key="k",
                timeout_seconds=1.0,
                state_dir=root / "state",
                display_name="Sun",
                profile_summary="dev",
                identity_source="environment",
                dry_run=False,
            )
            store = memory_hook.StateStore(config)
            args = memory_hook.build_parser().parse_args(["capture", "--source", "antigravity", "--no-flush"])
            stdin_payload = {
                "conversationId": conv_id,
                "workspacePaths": ["/Users/test/workspace/memory-hub"],
                "transcriptPath": str(compact),
                "hookEventName": "Stop",
                "terminationReason": "NO_TOOL_CALL",
            }
            out = io.StringIO()
            with patch("sys.stdin", io.StringIO(json.dumps(stdin_payload))), redirect_stdout(out):
                rc = memory_hook.command_capture(args, config, store)
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out.getvalue().strip()), {"decision": ""})
            with store.connect() as conn:
                row = conn.execute("SELECT * FROM jobs").fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["transcript_path"], str(full))
            self.assertEqual(row["session_id"], f"antigravity:memory-hub:{conv_id}")
            snap = json.loads(gzip.decompress(Path(row["snapshot_path"]).read_bytes()).decode("utf-8"))
            full_pkg = json.loads(gzip.decompress(Path(row["full_path"]).read_bytes()).decode("utf-8"))
            self.assertEqual(snap["source"]["format"], "antigravity-jsonl")
            self.assertEqual(full_pkg["source"]["format"], "antigravity-jsonl")
            self.assertEqual(snap["full_session"]["object_name"], f"antigravity/{conv_id}.jsonl")
            self.assertEqual(full_pkg["event_count"], 5)

            # USER_CANCELED skips enqueue and still prints valid Stop JSON
            out_cancel = io.StringIO()
            canceled = dict(stdin_payload, conversationId="021ef608-0417-40eb-a61e-9b9690046247", terminationReason="USER_CANCELED")
            with patch("sys.stdin", io.StringIO(json.dumps(canceled))), redirect_stdout(out_cancel):
                rc2 = memory_hook.command_capture(args, config, store)
            self.assertEqual(rc2, 0)
            self.assertEqual(json.loads(out_cancel.getvalue().strip()), {"decision": ""})
            with store.connect() as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 1)

    def test_memory_hook_recall_antigravity_outputs_inject_steps_and_empty_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = memory_hook.Config(
                hub_url="http://127.0.0.1:9",
                default_user_id="sun",
                agent_id="antigravity",
                archive_project_id="agent-history",
                api_key="k",
                timeout_seconds=1.0,
                state_dir=root / "state",
                display_name="Sun",
                profile_summary="dev",
                identity_source="environment",
                dry_run=False,
            )
            args = memory_hook.build_parser().parse_args(["recall", "--source", "antigravity"])
            payload = {
                "conversationId": "2a35fbe4-550c-4db4-892b-b3341f8f34fc",
                "workspacePaths": ["/Users/test/workspace/memory-hub"],
                "lastUserInput": "<USER_REQUEST>\n检查 memory-hub 如何支持 antigravity\n</USER_REQUEST>",
                "hookEventName": "PreInvocation",
            }
            fake_search_resp = {
                "facts": [{"id": "m1", "summary": "s", "content": "c"}],
                "injection_context": "相关线索\n- 线索 A",
                "injection_context_status": "completed",
                "quality": {"candidates": 3, "kept": 1},
                "audit": {"stage_b": {"items": [{"text": "线索 A"}], "input_sources": [{"result_id": "m1", "memory_id": "m1"}]}},
                "retrieval": {"retrieval_id": "ret-1"},
                "raw_response": {"retrieval_id": "ret-1"},
            }
            out1 = io.StringIO()
            with patch("sys.stdin", io.StringIO(json.dumps(payload))), \
                    patch.object(memory_hook.HubClient, "search_response", return_value=fake_search_resp), \
                    redirect_stdout(out1), redirect_stderr(io.StringIO()):
                rc1 = memory_hook.command_recall(args, config)
            self.assertEqual(rc1, 0)
            parsed1 = json.loads(out1.getvalue().strip())
            self.assertIn("injectSteps", parsed1)
            self.assertIn("线索 A", parsed1["injectSteps"][0]["systemMessage"]["systemMessage"])

            # Duplicate recall on turn 2 must output {} (valid JSON)
            out2 = io.StringIO()
            with patch("sys.stdin", io.StringIO(json.dumps(payload))), \
                    redirect_stdout(out2), redirect_stderr(io.StringIO()):
                rc2 = memory_hook.command_recall(args, config)
            self.assertEqual(rc2, 0)
            self.assertEqual(json.loads(out2.getvalue().strip()), {})

    def test_upload_sessions_and_sweep_deduplicate_chunks_and_skip_subagents(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            top_id = "fab2d1b6-2c46-4ebd-bd7a-919109068adb"
            sub_id = "11111111-2222-3333-4444-555555555555"
            _, full_top = _create_agy_fixture(root, top_id, "file:///Users/test/Documents/ObsidianVault", "Top Session")
            _create_agy_fixture(
                root,
                sub_id,
                "file:///Users/test/Documents/ObsidianVault",
                "Subagent Session",
                parent_id=top_id,
                nesting_depth=1,
            )
            brain_dir = root / ".gemini" / "antigravity" / "brain"
            collected = upload_sessions.collect_files([str(brain_dir)])
            self.assertEqual([p.resolve() for p in collected], [full_top.resolve()])
            self.assertEqual(collected[0].name, "transcript_full.jsonl")

            scanned = upload_sessions.scan_session_file(collected[0], None)
            self.assertIsNotNone(scanned)
            assert scanned is not None
            self.assertEqual(scanned.source, "antigravity")
            self.assertEqual(scanned.source_session_id, top_id)
            self.assertEqual(scanned.cwd, os.path.normpath("/Users/test/Documents/ObsidianVault"))
            self.assertEqual(scanned.claude_summary, "Top Session")
            self.assertEqual(upload_sessions._full_object_name(scanned), f"antigravity/{top_id}.jsonl")
            full_pkg = json.loads(gzip.decompress(upload_sessions.build_full_package_bytes(scanned, f"antigravity:obsidianvault:{top_id}")))
            self.assertEqual(full_pkg["source"]["format"], "antigravity-jsonl")

            uuid, cwd, first_user = sweep_missed_sessions.parse_session_file(str(full_top), "antigravity")
            self.assertEqual(uuid, top_id)
            self.assertEqual(cwd, os.path.normpath("/Users/test/Documents/ObsidianVault"))
            self.assertEqual(first_user, "排查 memory-hub Antigravity 会话上传失败问题")


if __name__ == "__main__":
    unittest.main()

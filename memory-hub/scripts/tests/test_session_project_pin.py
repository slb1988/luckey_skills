"""同一原始 session 的 Hub session_id 只由起始目录决定，中途 cd 不得拆分。

事故：2026-12-11 Claude 会话 78edc9c8 起始于 Matcha，中途 cd 到 Matcha/docs/handoffs，
hook 按当前 cwd 派生 project，同一 transcript 被归档成 claude:matcha:* 与
claude:handoffs:* 两个 Hub session。
"""
import io
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from memory_hook import (
    Config,
    StateStore,
    archived_session_project,
    command_capture,
    search_requester_session_id,
    transcript_start_cwd,
)

START = "/nonexistent-pin-test/Matcha"
SUBDIR = "/nonexistent-pin-test/Matcha/docs/handoffs"
UUID = "78edc9c8-9762-47a3-a5cb-73075ce82a11"


def _record(cwd: str, role: str, text: str) -> str:
    return json.dumps(
        {"type": role, "sessionId": UUID, "cwd": cwd, "entrypoint": "cli",
         "message": {"role": role, "content": text}},
        ensure_ascii=False,
    )


class SessionProjectPinTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.transcript = self.root / ("%s.jsonl" % UUID)
        self.config = Config(
            hub_url="http://127.0.0.1:1",
            default_user_id=None,
            agent_id="test-agent",
            archive_project_id="agent-history",
            api_key=None,
            timeout_seconds=0.1,
            state_dir=self.root / "state",
        )
        self.store = StateStore(self.config)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, *lines: str) -> None:
        with self.transcript.open("a", encoding="utf-8") as handle:
            for line in lines:
                handle.write(line + "\n")

    def capture(self, hook_cwd: str) -> None:
        args = SimpleNamespace(user_id=None, source="claude", flush_limit=10, verbose=False)
        hook = {
            "session_id": UUID,
            "transcript_path": str(self.transcript),
            "cwd": hook_cwd,
            "hook_event_name": "SessionEnd",
        }
        with patch("sys.stdin", io.StringIO(json.dumps(hook))):
            with patch.dict(os.environ) as env:
                env.pop("MEMORY_HUB_SKIP_CAPTURE", None)
                env["MEMORY_HUB_CHAT_HUB_PROJECT_ROUTING"] = "0"
                self.assertEqual(command_capture(args, self.config, self.store), 0)

    def session_ids(self) -> list:
        with sqlite3.connect(self.store.database_path) as connection:
            return [row[0] for row in connection.execute(
                "SELECT session_id FROM jobs ORDER BY job_id")]

    def test_start_cwd_reads_first_recorded_cwd(self):
        self.write('{"type":"permission-mode"}', _record(START, "user", "hi"),
                   _record(SUBDIR, "assistant", "ok"))
        self.assertEqual(transcript_start_cwd(self.transcript, "claude"), START)

    def test_first_capture_after_cd_uses_start_directory(self):
        # 第一次 Stop 前就已 cd 到子目录：hook cwd 是 handoffs，归属仍按起始 Matcha
        self.write(_record(START, "user", "fix it"), _record(SUBDIR, "assistant", "cd done"))
        self.capture(SUBDIR)
        self.assertEqual(self.session_ids(), ["claude:matcha:%s" % UUID])

    def test_cd_mid_session_keeps_same_hub_session(self):
        self.write(_record(START, "user", "fix it"), _record(START, "assistant", "ok"))
        self.capture(START)
        self.write(_record(SUBDIR, "user", "write handoff"), _record(SUBDIR, "assistant", "done"))
        self.capture(SUBDIR)
        self.write(_record(START, "user", "commit"), _record(START, "assistant", "pushed"))
        self.capture(START)
        ids = self.session_ids()
        self.assertEqual(len(ids), 3)
        self.assertEqual(set(ids), {"claude:matcha:%s" % UUID})

    def test_spool_pin_wins_over_transcript_cwd(self):
        # 已有 Hub session 的 project（首个 completed job）优先，保持既有 session_id 稳定
        self.write(_record(START, "user", "a"), _record(START, "assistant", "b"))
        with sqlite3.connect(self.store.database_path) as connection:
            for job_id, project, state in ((1, "legacy-project", "completed"),
                                           (2, "handoffs", "completed")):
                connection.execute(
                    "INSERT INTO jobs (job_id, user_id, source, source_session_id, session_id, cwd,"
                    " transcript_path, sha256, size_bytes, last_user, last_assistant, state, created_at,"
                    " updated_at, project_id)"
                    " VALUES (?, 'u', 'claude', ?, ?, '', ?, ?, 1, '', '', ?, 0, 0, ?)",
                    (job_id, UUID, "claude:%s:%s" % (project, UUID), str(self.transcript),
                     "sha-%d" % job_id, state, project),
                )
        self.assertEqual(self.store.pinned_project("claude", UUID), "legacy-project")
        self.capture(SUBDIR)
        self.assertEqual(self.session_ids()[-1], "claude:legacy-project:%s" % UUID)
        self.assertEqual(
            set(self.store.hub_session_ids_by_transcript().values()),
            {"claude:legacy-project:%s" % UUID},
        )

    def test_failed_first_job_does_not_pin(self):
        with sqlite3.connect(self.store.database_path) as connection:
            connection.execute(
                "INSERT INTO jobs (user_id, source, source_session_id, session_id, cwd,"
                " transcript_path, sha256, size_bytes, last_user, last_assistant, state, created_at,"
                " updated_at, project_id)"
                " VALUES ('u', 'claude', ?, 'x', '', '', 'sha', 1, '', '', 'failed', 0, 0, 'bad')",
                (UUID,),
            )
        self.assertIsNone(self.store.pinned_project("claude", UUID))

    def test_recall_and_search_requester_follow_archive_project(self):
        self.write(_record(START, "user", "fix it"))
        hook = {"transcript_path": str(self.transcript)}
        # 尚无 spool 记录：按 transcript 起始目录
        self.assertEqual(
            archived_session_project(self.config, "claude", UUID, hook, "handoffs"), "matcha"
        )
        self.capture(SUBDIR)
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": UUID}):
            requester = search_requester_session_id(
                None, None, SUBDIR, self.config.archive_project_id, self.config
            )
        self.assertEqual(requester, "claude:matcha:%s" % UUID)


if __name__ == "__main__":
    unittest.main()

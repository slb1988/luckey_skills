"""原始日志回源（R 路线）客户端：search/recall 回源小节、evidence search/read/pull 子命令。"""

import gzip
import io
import threading
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from memory_hook import (
    RAW_LOG_SECTION_TITLE,
    Config,
    HubClient,
    HubError,
    UserProfile,
    build_parser,
    command_evidence,
    command_search,
    evidence_since,
    prune_evidence_cache,
    render_raw_log_section,
)


def make_config(directory):
    return Config(
        hub_url="http://memory.test", default_user_id="user-a", agent_id="claude",
        archive_project_id="agent-history", api_key=None, timeout_seconds=8,
        state_dir=Path(directory),
    )


def search_payload(raw_log=None, pointers=None):
    payload = {
        "results": [{"result_id": "m1", "memory_ids": ["m1"], "text": "x"}],
        "injection_context": "已确认\n- 结论",
        "retrieval_id": "ret-1", "query_hash": "h", "policy_version": "p",
        "quality": {"candidates": 1, "kept": 1, "stage_b": {"status": "completed"}},
        "scope": {"current_project_id": "project-a"},
        "audit": {"stage_a": {"status": "completed"}, "stage_b": {
            "status": "completed", "items": [], "rendered_items": [], "input_sources": []}},
        "experience_refs": [],
    }
    if raw_log is not None:
        payload["raw_log_recall"] = raw_log
    if pointers is not None:
        payload["source_pointers"] = pointers
    return payload


POINTER = {"status": "known", "slot_id": "s", "source_id": "e1", "memory_id": "m1",
           "session_id": "pi:memory-hub:abc", "session_version": 1,
           "step_from": "s1a2b3", "step_to": "s9f0e1", "indexed": True}


class RenderSectionTest(unittest.TestCase):
    def test_absent_or_control_arm_renders_nothing(self):
        self.assertEqual(render_raw_log_section({}, "ret-1")[0], "")
        self.assertEqual(render_raw_log_section(
            {"raw_log_recall": {"arm": "control", "unknown_slots": 2}}, "ret-1")[0], "")

    def test_raw_log_arm_renders_gap_hint_pointers_and_commands(self):
        text, stats = render_raw_log_section({
            "raw_log_recall": {"arm": "raw_log", "unknown_slots": 2, "empty_pool": False},
            "source_pointers": [POINTER, POINTER, {**POINTER, "indexed": False, "session_id": "x:y:z"}],
        }, "ret-1")
        self.assertTrue(text.startswith(RAW_LOG_SECTION_TITLE))
        self.assertIn("2 个问题点", text)
        self.assertEqual(text.count("- 来源 pi:memory-hub:abc 步骤 s1a2b3..s9f0e1"), 1)
        self.assertNotIn("x:y:z", text)
        self.assertIn('evidence search "<2-4 个具体词>" --ref ret-1', text)
        self.assertIn("evidence read <session_id> <step_id> --ref ret-1", text)
        self.assertEqual(stats["raw_log_pointers"], 1)
        self.assertTrue(stats["raw_log_offered"])

    def test_no_gap_and_no_pointer_renders_nothing(self):
        text, _ = render_raw_log_section(
            {"raw_log_recall": {"arm": "raw_log", "unknown_slots": 0, "empty_pool": False}}, None)
        self.assertEqual(text, "")


class SearchIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.config = make_config(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def run_search(self, response, env=None):
        def fake_request(_self, method, path, project_id, user_id, json_body=None, **_kw):
            return response

        stdout = io.StringIO()
        with patch.dict(os.environ, env or {}, clear=False), \
                patch("memory_hook.request_user_profile", return_value=UserProfile("user-a", "A", "s")), \
                patch("memory_hook.project_id_for_cwd", return_value="cwd-project"), \
                patch.object(HubClient, "request", fake_request), \
                redirect_stdout(stdout), redirect_stderr(io.StringIO()):
            code = command_search(build_parser().parse_args(["search", "q"]), self.config)
        return code, stdout.getvalue()

    def test_without_field_output_is_unchanged(self):
        _, baseline = self.run_search(search_payload())
        _, control = self.run_search(search_payload(raw_log={"arm": "control", "unknown_slots": 3}))
        self.assertEqual(baseline, control)
        self.assertNotIn(RAW_LOG_SECTION_TITLE, baseline)

    def test_raw_log_section_appended_and_env_switch(self):
        response = search_payload(raw_log={"arm": "raw_log", "unknown_slots": 1}, pointers=[POINTER])
        code, out = self.run_search(response)
        self.assertEqual(code, 0)
        self.assertIn(RAW_LOG_SECTION_TITLE, out)
        _, off = self.run_search(response, env={"MEMORY_HUB_RAW_LOG_HINT": "0"})
        self.assertNotIn(RAW_LOG_SECTION_TITLE, off)

    def test_malformed_field_fails_open(self):
        code, out = self.run_search(search_payload(raw_log={"arm": "raw_log", "unknown_slots": 1},
                                                   pointers="not-a-list"))
        self.assertEqual(code, 0)
        self.assertIn("结论", out)


class EvidenceCommandTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.config = make_config(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def invoke(self, argv, result=None, error=None):
        calls = []

        def fake_request(_self, method, path, project_id, user_id, json_body=None, agent_id=None, **_kw):
            calls.append({"method": method, "path": path, "project_id": project_id,
                          "body": json_body, "agent_id": agent_id})
            if error is not None:
                raise error
            return result

        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "sess-1"}, clear=False), \
                patch("memory_hook.request_user_profile", return_value=UserProfile("user-a", "A", "s")), \
                patch("memory_hook.project_id_for_cwd", return_value="cwd-project"), \
                patch.object(HubClient, "request", fake_request), \
                redirect_stdout(stdout), redirect_stderr(stderr):
            code = command_evidence(build_parser().parse_args(argv), self.config)
        return code, calls, stdout.getvalue(), stderr.getvalue()

    def test_search_body_and_output(self):
        result = {"hits": [{"session_id": "pi:memory-hub:abc", "step_id": "s1", "kind": "command",
                            "ok": False, "ts": "2026-12-01T00:00:00Z", "score": -7.4,
                            "snippet": "keepalive_timeout 太短"}],
                  "more": False, "index_complete": True, "indexed_through": "t"}
        code, calls, out, _ = self.invoke(
            ["evidence", "search", '"keepalive_timeout" nginx', "--kind", "command", "--since", "7d",
             "--session", "pi:memory-hub:abc", "--ref", "ret-1"], result=result)
        self.assertEqual(code, 0)
        body = calls[0]["body"]
        self.assertEqual(calls[0]["path"], "/v1/sessions/evidence/search")
        self.assertEqual(body["schema_version"], "session-evidence-search/1")
        self.assertEqual(body["kinds"], ["command"])
        self.assertEqual(body["session_ids"], ["pi:memory-hub:abc"])
        self.assertEqual(body["limit"], 10)
        self.assertEqual(body["retrieval_id"], "ret-1")
        self.assertEqual(body["requester_session_id"], "claude:cwd-project:sess-1")
        self.assertRegex(body["since"], r"^\d{4}-\d\d-\d\dT")
        self.assertIn("pi:memory-hub:abc s1 [command 失败]", out)
        self.assertIn("keepalive_timeout 太短", out)
        self.assertIn("index_complete=True", out)

    def test_search_disabled_and_invalid_query(self):
        disabled = HubError("raw log recall is not enabled", status_code=404,
                            error_code="RAW_LOG_RECALL_DISABLED")
        code, _, _, err = self.invoke(["evidence", "search", "x y"], error=disabled)
        self.assertEqual(code, 1)
        self.assertIn("RAW_LOG_RECALL_MODE", err)
        invalid = HubError('fts5: syntax error; use a double-quoted phrase "some-term"', status_code=422,
                           error_code="EVIDENCE_QUERY_INVALID")
        code, _, out, _ = self.invoke(["evidence", "search", "a-b", "--json"], error=invalid)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["outcome"], "rejected")

    def test_read_path_and_output(self):
        result = {"steps": [{"step_id": "s0", "seq": 1, "kind": "message", "role": "user", "ts": "t", "text": "问"},
                            {"step_id": "s1", "seq": 2, "kind": "command", "ts": "t", "ok": False, "text": "boom"}],
                  "more_before": False, "more_after": True, "truncated": False}
        code, calls, out, _ = self.invoke(
            ["evidence", "read", "pi:memory-hub:abc", "s1", "--window", "1", "--ref", "ret-1"], result=result)
        self.assertEqual(code, 0)
        call = calls[0]
        self.assertEqual(call["method"], "GET")
        self.assertTrue(call["path"].startswith("/v1/sessions/pi:memory-hub:abc/steps?"))
        self.assertIn("around=s1", call["path"])
        self.assertIn("window=1", call["path"])
        self.assertIn("retrieval_id=ret-1", call["path"])
        self.assertEqual(call["project_id"], "memory-hub")
        self.assertEqual(call["agent_id"], "pi")
        self.assertIn("boom", out)
        self.assertIn("<==", out)

    def test_read_rejects_invalid_ids_without_request(self):
        code, calls, _, _ = self.invoke(["evidence", "read", "bad id", "s1"])
        self.assertEqual(code, 1)
        self.assertEqual(calls, [])

    def test_since_parsing(self):
        self.assertIsNone(evidence_since(None))
        self.assertEqual(evidence_since("2026-12-01T00:00:00Z"), "2026-12-01T00:00:00Z")
        self.assertRegex(evidence_since("12h"), r"Z$")


EXPORT_TEXT = "### step s1 seq=1 kind=command role=- ts=t ok=false\nP4PORT=x make\nboom\n### step s2 seq=2 kind=message role=assistant ts=t ok=-\n修好了\n"


class EvidencePullTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Path(self.tmp.name) / "cache"
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                outer.requests.append({"path": self.path, "headers": dict(self.headers)})
                if self.headers.get("If-None-Match") == '"v1"':
                    self.send_response(304)
                    self.send_header("ETag", '"v1"')
                    self.end_headers()
                    return
                body = gzip.compress(EXPORT_TEXT.encode("utf-8"))
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Encoding", "gzip")
                self.send_header("ETag", '"v1"')
                self.send_header("X-Session-Version", "3")
                self.send_header("X-Export-Steps", "2")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.config = Config(
            hub_url="http://127.0.0.1:%d" % self.server.server_address[1], default_user_id="user-a",
            agent_id="claude", archive_project_id="agent-history", api_key=None, timeout_seconds=8,
            state_dir=Path(self.tmp.name))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def pull(self, *extra):
        stdout = io.StringIO()
        with patch.dict(os.environ, {"MEMORY_HUB_EVIDENCE_CACHE_DIR": str(self.cache),
                                     "CLAUDE_CODE_SESSION_ID": "sess-1"}, clear=False), \
                patch("memory_hook.request_user_profile", return_value=UserProfile("user-a", "A", "s")), \
                patch("memory_hook.project_id_for_cwd", return_value="cwd-project"), \
                redirect_stdout(stdout), redirect_stderr(io.StringIO()):
            code = command_evidence(build_parser().parse_args(
                ["evidence", "pull", "pi:memory-hub:abc", "--json", "--ref", "ret-1", *extra]), self.config)
        return code, json.loads(stdout.getvalue())

    def test_download_then_cached_and_no_body_in_output(self):
        code, first = self.pull()
        self.assertEqual(code, 0)
        self.assertEqual(first["outcome"], "downloaded")
        path = Path(first["path"])
        self.assertEqual(path.read_text(encoding="utf-8"), EXPORT_TEXT)
        self.assertEqual(first["steps"], "2")
        self.assertNotIn("boom", json.dumps(first, ensure_ascii=False))
        request = self.requests[0]
        self.assertTrue(request["path"].startswith("/v1/sessions/pi:memory-hub:abc/export?"))
        self.assertIn("retrieval_id=ret-1", request["path"])
        self.assertEqual(request["headers"].get("X-Project-Id"), "memory-hub")
        code, second = self.pull()
        self.assertEqual(second["outcome"], "cached")
        self.assertEqual(self.requests[1]["headers"].get("If-None-Match"), '"v1"')
        self.assertEqual(Path(second["path"]).read_text(encoding="utf-8"), EXPORT_TEXT)
        code, third = self.pull("--refresh")
        self.assertEqual(third["outcome"], "downloaded")
        self.assertIsNone(self.requests[2]["headers"].get("If-None-Match"))

    def test_prune_by_age_and_total(self):
        self.cache.mkdir(parents=True)
        old, recent, keep = (self.cache / n for n in ("old.txt", "recent.txt", "keep.txt"))
        for p in (old, recent, keep):
            p.write_text("x" * 10)
        now = 10 * 86400
        os.utime(old, (now - 8 * 86400, now - 8 * 86400))
        os.utime(recent, (now - 60, now - 60))
        os.utime(keep, (now - 9 * 86400, now - 9 * 86400))
        with patch("memory_hook.EVIDENCE_CACHE_MAX_BYTES", 15):
            result = prune_evidence_cache(self.cache, keep=keep, now=now)
        self.assertFalse(old.exists())
        self.assertTrue(keep.exists())
        self.assertFalse(recent.exists())
        self.assertEqual(result["removed"], 2)


class ClippedHintTest(EvidenceCommandTest):
    def test_search_prints_pull_hint_for_clipped_sessions(self):
        result = {"hits": [{"session_id": "pi:memory-hub:abc", "step_id": "s1", "kind": "command",
                            "ts": "t", "score": -1, "snippet": "x", "session_clipped": True},
                           {"session_id": "pi:memory-hub:def", "step_id": "s2", "kind": "message",
                            "ts": "t", "score": -1, "snippet": "y", "session_clipped": False}],
                  "more": False, "index_complete": True}
        _, _, out, _ = self.invoke(["evidence", "search", "x y", "--ref", "ret-1"], result=result)
        self.assertIn("evidence pull pi:memory-hub:abc --ref ret-1", out)
        self.assertNotIn("evidence pull pi:memory-hub:def", out)


if __name__ == "__main__":
    unittest.main()

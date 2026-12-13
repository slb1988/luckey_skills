"""Simulated collector and clock; no start, credentials, DB or production writes."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sync_all as sync


class CollectionTests(unittest.TestCase):
    def collect(self, backlog, *args, step=300, stopped=None):
        child = Mock(pid=42, returncode=0)
        child.poll.return_value = None
        cli = Mock(_children={})
        cli.get_status.return_value = dict(instance="old")
        cli.running.return_value = False
        cli.start.side_effect = lambda: cli._children.update({child.pid: child})
        initial = dict(state="running", pid=child.pid, instance="new", started_at=100,
                       output=str(sync.SOURCE), errors=[])
        now = 0
        last = initial

        def statuses():
            nonlocal now, last
            yield initial
            for n, value in enumerate(backlog, 1):
                now += step
                if value is not None:
                    last = dict(initial, last_poll=100 + now, catching_up=value,
                                change_sequence=n, changes_this_poll=1)
                yield last
            self.fail("read beyond supplied polls")

        running = statuses()
        def status():
            if child.terminate.called:
                return {**last, "state": "stopped", **(stopped or {})}
            return next(running)

        clock = SimpleNamespace(time=lambda: 100, monotonic=lambda: now, sleep=lambda _: None)
        worker = Mock()
        worker.parent.__truediv__ = Mock(return_value=Mock(exists=lambda: False))
        disk = Mock(free=100 * 1024**3)
        self.addCleanup(child.terminate.assert_called_once_with)
        self.addCleanup(child.wait.assert_called_once_with, timeout=240)
        with patch.multiple(sync, cli=cli, idle_collector=lambda _: True, WORKER=worker,
                            time=clock, signal=Mock(), A=sync.ARGS.parse_args(args),
                            status=status, stage=Mock(), shutil=Mock(disk_usage=lambda _: disk)):
            return sync.collect()

    def test_default_continues_past_eight_polls_and_45_minutes(self):
        self.assertEqual(self.collect([True] * 15 + [False, False]), (17, True, 17))

    def test_duplicate_status_does_not_count_and_backlog_resets_streak(self):
        self.assertEqual(self.collect([False, None, True, False, False]), (5, True, 4))

    def test_explicit_increment_only(self):
        self.assertEqual(self.collect([True] * 3, "--max-polls", "3"), (3, False, 3))

    def test_stale_status_is_failure_even_after_two_polls(self):
        with self.assertRaisesRegex(RuntimeError, "no fresh poll"):
            self.collect([True, True] + [None] * 10)

    def test_changed_stop_waterline_not_reported_caught_up(self):
        with self.assertRaisesRegex(ValueError, "stop poll drift"):
            self.collect([False, False], stopped={"change_sequence": 3, "catching_up": True})

    def test_poll_error_never_counts_as_stable(self):
        with self.assertRaisesRegex(ValueError, "incomplete poll"):
            self.collect([False, 0])


if __name__ == "__main__":
    unittest.main()

"""模型下载的进度写入节流：同阶段每秒最多一次，阶段切换与取消语义不变。"""

from __future__ import annotations

import unittest

from backend.video_summary.generation.progress_throttle import ThrottledProgressReporter


class _Reporter:
    def __init__(self) -> None:
        self.updates: list[tuple[str, float | None, str | None]] = []
        self.terminals: list[tuple[str, object]] = []
        self.cancel_checks = 0
        self.cancel_requested = False

    def update(self, stage, progress=None, detail=None) -> None:
        self.updates.append((stage, progress, detail))

    def completed(self, detail=None) -> None:
        self.terminals.append(("completed", detail))

    def failed(self, message) -> None:
        self.terminals.append(("failed", message))

    def cancelled(self, detail=None) -> None:
        self.terminals.append(("cancelled", detail))

    def is_cancel_requested(self) -> bool:
        self.cancel_checks += 1
        return self.cancel_requested

    def raise_if_cancelled(self) -> None:
        self.cancel_checks += 1
        if self.cancel_requested:
            raise RuntimeError("已取消")


class ThrottledProgressReporterTests(unittest.TestCase):
    def test_same_stage_updates_are_limited_to_one_per_interval(self) -> None:
        reporter = _Reporter()
        now = [0.0]
        throttled = ThrottledProgressReporter(reporter, clock=lambda: now[0])

        throttled.update("download", 5.0, "chunk-1")
        now[0] = 0.2
        throttled.update("download", 6.0, "chunk-2")
        now[0] = 0.9
        throttled.update("download", 7.0, "chunk-3")
        self.assertEqual([item[1] for item in reporter.updates], [5.0])

        now[0] = 1.0
        throttled.update("download", 8.0, "chunk-4")
        self.assertEqual([item[1] for item in reporter.updates], [5.0, 8.0])

    def test_stage_changes_always_forward(self) -> None:
        reporter = _Reporter()
        now = [0.0]
        throttled = ThrottledProgressReporter(reporter, clock=lambda: now[0])

        throttled.update("download", 90.0, "almost")
        throttled.update("validate", 95.0, "checking")
        self.assertEqual([item[0] for item in reporter.updates], ["download", "validate"])

    def test_terminal_and_cancel_calls_are_delegated(self) -> None:
        reporter = _Reporter()
        throttled = ThrottledProgressReporter(reporter, clock=lambda: 0.0)

        throttled.completed("done")
        throttled.failed("boom")
        throttled.cancelled("stop")
        self.assertEqual(
            reporter.terminals,
            [("completed", "done"), ("failed", "boom"), ("cancelled", "stop")],
        )
        self.assertFalse(throttled.is_cancel_requested())
        reporter.cancel_requested = True
        with self.assertRaises(RuntimeError):
            throttled.raise_if_cancelled()

    def test_negative_interval_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            ThrottledProgressReporter(_Reporter(), interval_seconds=-1)

from __future__ import annotations

import unittest

from backend.video_summary.generation.cancellation import GenerationCancellationContext
from backend.video_summary.generation.usecases.generate_summary import (
    GenerateCancelledError,
    _ThrottledTranscribeProgress,
)


class _Reporter:
    def __init__(self) -> None:
        self.updates: list[tuple[str, float, str | None]] = []
        self.cancel_checks = 0
        self.cancelled = False

    def update(self, stage, progress=None, detail=None) -> None:
        self.updates.append((stage, progress, detail))

    def is_cancel_requested(self) -> bool:
        self.cancel_checks += 1
        return self.cancelled

    def raise_if_cancelled(self) -> None:
        self.cancel_checks += 1
        if self.cancelled:
            raise RuntimeError("已取消")


class TranscribeProgressThrottleTests(unittest.TestCase):
    def test_progress_writes_are_limited_to_one_per_second(self) -> None:
        reporter = _Reporter()
        now = [0.0]
        progress = _ThrottledTranscribeProgress(reporter, None, clock=lambda: now[0])

        progress(0.10)
        now[0] = 0.2
        progress(0.20)
        now[0] = 0.9
        progress(0.30)
        self.assertEqual([item[1] for item in reporter.updates], [25.5])

        now[0] = 1.0
        progress(0.40)
        self.assertEqual(len(reporter.updates), 2)
        self.assertAlmostEqual(reporter.updates[1][1], 42.0)

    def test_completion_ratio_always_reports(self) -> None:
        reporter = _Reporter()
        progress = _ThrottledTranscribeProgress(reporter, None, clock=lambda: 5.0)

        progress(0.5)
        progress(0.9)
        self.assertEqual(len(reporter.updates), 1)

        progress(1.0)
        self.assertEqual(len(reporter.updates), 2)
        self.assertAlmostEqual(reporter.updates[-1][1], 75.0)

        progress.flush()
        self.assertEqual(len(reporter.updates), 2)

    def test_flush_reports_last_throttled_ratio(self) -> None:
        """真实 ASR 收尾回调常是 0.99 级别，转写结束前要补报最后一次进度。"""

        reporter = _Reporter()
        now = [0.0]
        progress = _ThrottledTranscribeProgress(reporter, None, clock=lambda: now[0])

        progress(0.4)
        now[0] = 0.2
        progress(0.9987)
        self.assertEqual(len(reporter.updates), 1)

        progress.flush()
        self.assertEqual(len(reporter.updates), 2)
        self.assertAlmostEqual(reporter.updates[-1][1], 20.0 + 55.0 * 0.9987)

    def test_flush_respects_cancellation_without_writing(self) -> None:
        reporter = _Reporter()
        now = [0.0]
        cancellation = GenerationCancellationContext("job-1")
        progress = _ThrottledTranscribeProgress(reporter, cancellation, clock=lambda: now[0])

        progress(0.4)
        now[0] = 0.2
        progress(0.9)
        cancellation.request_cancel()

        with self.assertRaises(GenerateCancelledError):
            progress.flush()
        self.assertEqual(len(reporter.updates), 1)
        self.assertEqual(reporter.cancel_checks, 0)

    def test_flush_falls_back_to_reporter_cancel_check(self) -> None:
        reporter = _Reporter()
        now = [0.0]
        progress = _ThrottledTranscribeProgress(reporter, None, clock=lambda: now[0])

        progress(0.4)
        now[0] = 0.2
        progress(0.9)
        reporter.cancelled = True

        with self.assertRaises(RuntimeError):
            progress.flush()
        self.assertEqual(len(reporter.updates), 1)

    def test_cancellation_uses_context_without_querying_reporter(self) -> None:
        reporter = _Reporter()
        cancellation = GenerationCancellationContext("job-1")
        cancellation.request_cancel()
        progress = _ThrottledTranscribeProgress(reporter, cancellation)

        with self.assertRaises(GenerateCancelledError):
            progress(0.5)
        self.assertEqual(reporter.cancel_checks, 0)
        self.assertEqual(reporter.updates, [])

    def test_missing_context_falls_back_to_reporter_cancel_check(self) -> None:
        reporter = _Reporter()
        reporter.cancelled = True
        progress = _ThrottledTranscribeProgress(reporter, None)

        with self.assertRaises(GenerateCancelledError):
            progress(0.5)
        self.assertEqual(reporter.cancel_checks, 1)

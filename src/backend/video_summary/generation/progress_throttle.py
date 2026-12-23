"""进度上报装饰器：把写库密集的进度源按阶段时间节流。

``ports`` 只保留 Protocol 端口；这个具体实现包装任意 ``ProgressReporter``，
供逐 chunk 回调的上游（如模型下载）复用。
"""

from __future__ import annotations

import time
from typing import Callable

from backend.video_summary.generation.ports import ProgressReporter


class ThrottledProgressReporter:
    """对同一阶段的进度写入按时间节流，阶段切换与终态回调始终转发。

    模型下载在字节流回调里逐 chunk 上报，SQL reporter 每次写入都要加锁读取
    任务并追加事件；同阶段进度合并为每 ``interval_seconds`` 最多一次，阶段
    变化（download → validate）不会丢，取消检查仍逐次透传。
    """

    def __init__(
        self,
        reporter: ProgressReporter,
        *,
        interval_seconds: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if interval_seconds < 0:
            raise ValueError("interval_seconds must not be negative.")
        self._reporter = reporter
        self._interval = interval_seconds
        self._clock = clock
        self._stage: str | None = None
        self._last_forwarded = float("-inf")

    def update(self, stage: str, progress: float | None = None, detail: str | None = None) -> None:
        now = self._clock()
        if stage != self._stage or now - self._last_forwarded >= self._interval:
            self._stage = stage
            self._last_forwarded = now
            self._reporter.update(stage, progress, detail)

    def completed(self, detail: str | None = None) -> None:
        self._reporter.completed(detail)

    def failed(self, message: str) -> None:
        self._reporter.failed(message)

    def cancelled(self, detail: str | None = None) -> None:
        self._reporter.cancelled(detail)

    def is_cancel_requested(self) -> bool:
        return self._reporter.is_cancel_requested()

    def raise_if_cancelled(self) -> None:
        self._reporter.raise_if_cancelled()

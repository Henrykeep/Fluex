"""视频级对话门禁用存在性查询，不加载总结内容。"""

from types import SimpleNamespace

from backend.agent.memory.context import AgentContext
from backend.api.routes.agent import _resolve_summary_block_message


class _ForbiddenSummary:
    def run(self, *args, **kwargs):
        raise AssertionError("the video chat gate must not load the whole summary")


def _context() -> AgentContext:
    return AgentContext(session_id="session", scope_type="video", series_id="series-1", video_id="video-1")


def test_video_chat_gate_checks_summary_existence_only():
    calls: list[tuple[str, str]] = []

    def has_video_summary(series_id: str, video_id: str) -> bool:
        calls.append((series_id, video_id))
        return True

    container = SimpleNamespace(
        linked_series_workspace=SimpleNamespace(has_video_summary=has_video_summary),
        get_video_summary=_ForbiddenSummary(),
    )

    assert _resolve_summary_block_message(_context(), container) is None
    assert calls == [("series-1", "video-1")]


def test_video_chat_gate_blocks_a_missing_summary():
    container = SimpleNamespace(
        linked_series_workspace=SimpleNamespace(has_video_summary=lambda series_id, video_id: False),
        get_video_summary=_ForbiddenSummary(),
    )

    assert _resolve_summary_block_message(_context(), container) == "当前视频尚未生成 AI 概况，请先生成概况后再进行对话。"

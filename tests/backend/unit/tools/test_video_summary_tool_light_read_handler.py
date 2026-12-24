"""get_video_summary 工具只回传 payload 字段，不走展开章节转写的完整读取。"""

from backend.agent.memory.context import AgentContext
from backend.agent.schemas.tool_calls import GetVideoSummaryCall
from backend.video_summary.library.models import VideoSummaryDTO
from backend.video_summary.tools.library_info import create_get_video_summary_handler


class _LightSummaryWorkspace:
    """Only answers the light summary read; expanding chapter transcripts fails the test."""

    def __init__(self, summary):
        self._summary = summary

    def get_video_summary(self, series_id, video_id):
        raise AssertionError("summary tool must not expand chapter transcripts")

    def get_video_summary_context(self, series_id, video_id):
        if self._summary is None or self._summary.video_id != video_id:
            return None
        return self._summary


def _context() -> AgentContext:
    return AgentContext(
        session_id="series|series-1",
        workspace_title="Workspace",
        scope_type="series",
        series_id="series-1",
    )


def _summary() -> VideoSummaryDTO:
    return VideoSummaryDTO(
        series_id="series-1",
        video_id="video-1",
        title="Video",
        summary={
            "one_sentence_summary": "One line.",
            "core_problem": "Core problem.",
            "key_takeaways": ["takeaway"],
            "chapters": [
                {
                    "id": "chapter-1",
                    "title": "Chapter",
                    "summary": "Body",
                    "key_points": ["point"],
                    "start_seconds": 0.0,
                    "end_seconds": 5.0,
                    "transcript_segments": [{"start_seconds": 0.0, "text": "discarded"}],
                    "image_url": "/api/videos/series-1/video-1/screenshots/chapter-01.jpg",
                }
            ],
        },
    )


def test_video_summary_tool_reads_the_light_summary_payload():
    handler = create_get_video_summary_handler(_LightSummaryWorkspace(_summary()))

    result = handler(GetVideoSummaryCall(video_id="video-1"), _context())

    assert result.status == "ok"
    assert result.payload == {
        "series_id": "series-1",
        "video_id": "video-1",
        "title": "Video",
        "generated": True,
        "one_sentence_summary": "One line.",
        "core_problem": "Core problem.",
        "key_takeaways": ["takeaway"],
        "chapters": [
            {
                "chapter_id": "chapter-1",
                "title": "Chapter",
                "summary": "Body",
                "key_points": ["point"],
                "start_seconds": 0.0,
                "end_seconds": 5.0,
            }
        ],
    }


def test_video_summary_tool_reports_a_missing_summary():
    handler = create_get_video_summary_handler(_LightSummaryWorkspace(None))

    result = handler(GetVideoSummaryCall(video_id="video-1"), _context())

    assert result.status == "not_found"
    assert result.payload == {"series_id": "series-1", "video_id": "video-1", "generated": False}

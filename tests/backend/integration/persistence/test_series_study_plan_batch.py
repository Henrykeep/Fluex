"""系列学习计划按系列批量读取轻量总结，查询数与视频数无关。"""

import asyncio
import json
from types import SimpleNamespace

from sqlalchemy import event, text

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository
from backend.video_summary.library.usecases.study_plan import GenerateStudyPlan


def _seed_summary(mysql_sessions, *, video_id: str, sentence: str) -> None:
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO summaries (video_id,content_version,title,markdown,payload,content_format_version)
            VALUES (:video,1,:title,'# Video',:payload,1)"""),
            {"video": video_id, "title": sentence, "payload": json.dumps({
                "one_sentence_summary": f"{sentence} summary",
                "chapters": [{"title": f"{sentence} Chapter", "summary": "Chapter body",
                              "key_points": ["point"], "start_seconds": 0, "end_seconds": 120}],
            })})
        session.execute(text("INSERT INTO transcripts (video_id,content_version,language,source_type) VALUES (:video,1,'zh','asr')"),
            {"video": video_id})
        session.execute(text("""INSERT INTO transcript_segments (id,video_id,content_version,ordinal,start_ms,end_ms,text)
            VALUES (:id,:video,1,0,0,2000,'spoken line')"""),
            {"id": new_ulid(), "video": video_id})


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _selects(statements):
    return [item for item in statements if item.lstrip().upper().startswith("SELECT")]


class _PerVideoReader:
    """隐藏批量能力，让学习计划退回逐视频轻量读取。"""

    def __init__(self, workspace):
        self._workspace = workspace

    def __getattr__(self, name):
        if name == "get_series_summary_contexts":
            raise AttributeError(name)
        return getattr(self._workspace, name)


class _RecordingStudyPlanGenerator:
    def __init__(self):
        self.prompt_videos = None

    async def aplan(self, *, title, context, daily_minutes, videos):
        self.prompt_videos = videos
        return SimpleNamespace(sessions=[SimpleNamespace(
            chapters=[chapter["id"] for video in videos for chapter in video["chapters"]],
        )])

    async def acopy(self, **kwargs):
        raise AssertionError("a valid model split must not fall back")


def test_series_study_plan_uses_one_batch_summary_read(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    second_id = control.create_video(series_id=series_id, title="Second", source_kind="local")
    third_id = control.create_video(series_id=series_id, title="Third", source_kind="local")
    _seed_summary(mysql_sessions, video_id=video_id, sentence="First.")
    _seed_summary(mysql_sessions, video_id=second_id, sentence="Second.")
    _seed_summary(mysql_sessions, video_id=third_id, sentence="Third.")

    generator = _RecordingStudyPlanGenerator()
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        plan = asyncio.run(GenerateStudyPlan(workspace, generator).for_series(series_id, daily_minutes=30))
    finally:
        stop()

    selects = _selects(statements)
    # 一条系列批量总结（取 summary payload）；不再出现逐视频总结查询，也不读转写分片。
    assert sum("summary_payload" in item for item in selects) == 1
    assert not any("FROM summaries su JOIN videos v" in item for item in selects)
    assert not any("transcript_segments" in item for item in selects)
    assert plan is not None
    reference = _RecordingStudyPlanGenerator()
    asyncio.run(GenerateStudyPlan(_PerVideoReader(workspace), reference).for_series(series_id, daily_minutes=30))
    assert generator.prompt_videos == reference.prompt_videos
    assert {video["video"] for video in generator.prompt_videos} == {"First.", "Second.", "Third."}


def test_series_study_plan_skips_videos_without_summary(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    transcript_only_id = control.create_video(series_id=series_id, title="Transcript Only", source_kind="local")
    _seed_summary(mysql_sessions, video_id=video_id, sentence="First.")
    with mysql_sessions.begin() as session:
        session.execute(text("INSERT INTO transcripts (video_id,content_version,language,source_type) VALUES (:video,1,'zh','asr')"),
            {"video": transcript_only_id})
        session.execute(text("""INSERT INTO transcript_segments (id,video_id,content_version,ordinal,start_ms,end_ms,text)
            VALUES (:id,:video,1,0,0,2000,'pending line')"""),
            {"id": new_ulid(), "video": transcript_only_id})

    generator = _RecordingStudyPlanGenerator()
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        plan = asyncio.run(GenerateStudyPlan(workspace, generator).for_series(series_id, daily_minutes=30))
    finally:
        stop()

    selects = _selects(statements)
    # 批量映射存在该视频 key（值为 None）：直接跳过，不触发逐视频回退。
    assert sum("summary_payload" in item for item in selects) == 1
    assert not any("FROM summaries su JOIN videos v" in item for item in selects)
    assert [video["video"] for video in generator.prompt_videos] == ["First."]
    assert plan is not None

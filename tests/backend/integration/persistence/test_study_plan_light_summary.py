"""学习计划生成改用轻量总结读取，不再为章节信息加载全文转写。"""

import asyncio
import json
from types import SimpleNamespace

from sqlalchemy import event, text

from backend.video_summary.library.usecases.study_plan import GenerateStudyPlan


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


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _selects(statements):
    return [item for item in statements if item.lstrip().upper().startswith("SELECT")]


def _seed_summary(mysql_sessions, *, video_id: str) -> None:
    payload = {
        "one_sentence_summary": "One line.",
        "core_problem": "Why?",
        "chapters": [
            {"id": "c1", "title": "Alpha", "summary": "First chapter.", "key_points": ["a"],
             "start_seconds": 0, "end_seconds": 120},
        ],
    }
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO summaries (video_id,content_version,title,markdown,payload,content_format_version)
            VALUES (:video,1,'Video','# Video',:payload,1)"""),
            {"video": video_id, "payload": json.dumps(payload)})


def test_video_study_plan_reads_the_light_summary(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    _seed_summary(mysql_sessions, video_id=video_id)
    generator = _RecordingStudyPlanGenerator()

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        plan = asyncio.run(GenerateStudyPlan(workspace, generator).for_video(series_id, video_id, daily_minutes=30))
    finally:
        stop()

    selects = _selects(statements)
    assert not any("transcript_segments" in item for item in selects)
    assert sum("FROM summaries" in item for item in selects) == 1
    assert plan["sessions"][0]["segments"][0]["chapter_title"] == "Alpha"
    assert generator.prompt_videos[0]["chapters"][0]["chapter"] == "Alpha"
    assert generator.prompt_videos[0]["chapters"][0]["summary"] == "First chapter."
    assert generator.prompt_videos[0]["chapters"][0]["key_points"] == ["a"]


def test_series_study_plan_reads_light_summaries_in_one_batch(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    _seed_summary(mysql_sessions, video_id=video_id)
    generator = _RecordingStudyPlanGenerator()

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        plan = asyncio.run(GenerateStudyPlan(workspace, generator).for_series(series_id, daily_minutes=30))
    finally:
        stop()

    selects = _selects(statements)
    assert not any("transcript_segments" in item for item in selects)
    assert sum("summary_payload" in item for item in selects) == 1
    assert not any("FROM summaries su JOIN videos v" in item for item in selects)
    assert plan["sessions"][0]["segments"][0]["chapter_title"] == "Alpha"
    assert generator.prompt_videos[0]["chapters"][0]["chapter"] == "Alpha"

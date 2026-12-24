"""系列导图生成按系列批量读取轻量总结，不再读取章节转写分片。"""

import asyncio
import json

from sqlalchemy import event, text

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository
from backend.video_summary.library.usecases.series_mindmap_generation import GenerateSeriesMindmapFromLibrary


def _seed_summary(mysql_sessions, *, video_id: str, sentence: str, segment_count: int) -> None:
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO summaries (video_id,content_version,title,markdown,payload,content_format_version)
            VALUES (:video,1,:title,'# Video',:payload,1)"""),
            {"video": video_id, "title": sentence, "payload": json.dumps({
                "title": sentence,
                "one_sentence_summary": f"{sentence} summary",
                "chapters": [{"title": f"{sentence} Chapter", "summary": "Chapter body"}],
            })})
        session.execute(text("INSERT INTO transcripts (video_id,content_version,language,source_type) VALUES (:video,1,'zh','asr')"),
            {"video": video_id})
        session.execute(text("""INSERT INTO transcript_segments (id,video_id,content_version,ordinal,start_ms,end_ms,text)
            VALUES (:id,:video,1,:ordinal,:start,:end,:text)"""),
            [{"id": new_ulid(), "video": video_id, "ordinal": ordinal,
              "start": ordinal * 1000, "end": (ordinal + 1) * 1000, "text": f"line {ordinal}"}
             for ordinal in range(segment_count)])


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _selects(statements):
    return [item for item in statements if item.lstrip().upper().startswith("SELECT")]


class _PerVideoReader:
    """隐藏批量能力，让导图生成退回逐视频轻量读取。"""

    def __init__(self, workspace):
        self._workspace = workspace

    def __getattr__(self, name):
        if name == "get_series_summary_contexts":
            raise AttributeError(name)
        return getattr(self._workspace, name)


class _RecordingGenerator:
    def __init__(self):
        self.payload = None

    async def run(self, *, series_id, series_title, catalog, video_summaries, progress_reporter=None, max_depth=None):
        self.payload = video_summaries


def test_series_mindmap_uses_one_light_batch_read_without_segments(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    second_id = control.create_video(series_id=series_id, title="Second", source_kind="local")
    third_id = control.create_video(series_id=series_id, title="Third", source_kind="local")
    _seed_summary(mysql_sessions, video_id=video_id, sentence="First.", segment_count=2)
    _seed_summary(mysql_sessions, video_id=second_id, sentence="Second.", segment_count=2)
    _seed_summary(mysql_sessions, video_id=third_id, sentence="Third.", segment_count=2)

    generator = _RecordingGenerator()
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        asyncio.run(GenerateSeriesMindmapFromLibrary(workspace, generator).run(series_id))
    finally:
        stop()

    # get_series 1 + 批量总结 1 + 目录 1 + 导图 1，与视频数无关；不读章节转写分片。
    selects = _selects(statements)
    assert len(selects) == 4
    assert not any("transcript_segments" in item for item in selects)
    reference = _RecordingGenerator()
    asyncio.run(GenerateSeriesMindmapFromLibrary(_PerVideoReader(workspace), reference).run(series_id))
    assert generator.payload == reference.payload
    assert {item["title"] for item in generator.payload} == {"First.", "Second.", "Third."}
    assert generator.payload[0]["one_sentence_summary"].endswith("summary")

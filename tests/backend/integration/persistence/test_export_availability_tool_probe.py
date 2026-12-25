"""导出可用性用一次工具状态探针判断类型，不再逐个加载制品。"""

import json

from sqlalchemy import event, text

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository
from backend.video_summary.library.usecases import ExportSeriesArchive


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _selects(statements):
    return [item for item in statements if item.lstrip().upper().startswith("SELECT")]


def _seed_summary(mysql_sessions, *, video_id: str) -> None:
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO summaries (video_id,content_version,title,markdown,payload,content_format_version)
            VALUES (:video,1,'Video','# Video',:payload,1)"""),
            {"video": video_id, "payload": json.dumps({"one_sentence_summary": "One line.", "chapters": []})})


def _seed_full_video(mysql_sessions, *, video_id: str) -> None:
    _seed_summary(mysql_sessions, video_id=video_id)
    with mysql_sessions.begin() as session:
        session.execute(text("INSERT INTO transcripts (video_id,content_version,language,source_type) VALUES (:video,1,'zh','asr')"),
            {"video": video_id})
        session.execute(text("""INSERT INTO transcript_segments (id,video_id,content_version,ordinal,start_ms,end_ms,text)
            VALUES (:id,:video,1,0,0,2000,'first words')"""), {"id": new_ulid(), "video": video_id})
        session.execute(text("""INSERT INTO knowledge_cards (id,video_id,ordinal,title,kind,summary,details,tags,keywords,related_card_ids)
            VALUES (:id,:video,0,'Card','concept','Summary','Details',:tags,:keywords,:related)"""),
            {"id": new_ulid(), "video": video_id, "tags": json.dumps([]),
             "keywords": json.dumps([]), "related": json.dumps([])})
        session.execute(text("""INSERT INTO mindmaps (id,video_id,content_version,title,payload,row_version)
            VALUES (:id,:video,1,'Mindmap',:payload,1)"""),
            {"id": new_ulid(), "video": video_id, "payload": json.dumps({"title": "Mindmap"})})


def _seed_transcript_without_segments(mysql_sessions, *, video_id: str) -> None:
    _seed_summary(mysql_sessions, video_id=video_id)
    with mysql_sessions.begin() as session:
        session.execute(text("INSERT INTO transcripts (video_id,content_version,language,source_type) VALUES (:video,1,'zh','asr')"),
            {"video": video_id})


def _seed_transcript_only(mysql_sessions, *, video_id: str) -> None:
    """只有转写头、没有总结：mixed 必须按 generated 而非 available 判定为缺失。"""
    with mysql_sessions.begin() as session:
        session.execute(text("INSERT INTO transcripts (video_id,content_version,language,source_type) VALUES (:video,1,'zh','asr')"),
            {"video": video_id})


def test_availability_uses_one_tool_probe_per_video(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    transcript_only_id = control.create_video(series_id=series_id, title="Transcript Only", source_kind="local")
    bare_video_id = control.create_video(series_id=series_id, title="Bare", source_kind="local")
    no_summary_id = control.create_video(series_id=series_id, title="No Summary", source_kind="local")
    _seed_full_video(mysql_sessions, video_id=video_id)
    _seed_transcript_without_segments(mysql_sessions, video_id=transcript_only_id)
    _seed_transcript_only(mysql_sessions, video_id=no_summary_id)

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        availability = ExportSeriesArchive(workspace).availability(series_id)
    finally:
        stop()

    selects = _selects(statements)
    # get_series 1 条 + 系列批量存在性 1 条，查询数与视频数量无关。
    assert len(selects) == 2
    by_kind = {item.kind: item for item in availability}
    assert all(item.total == 4 for item in by_kind.values())
    # 有转写但没总结的视频：mixed 依据 overview.generated（而非 available）判为缺失。
    assert {item.id for item in by_kind["mixed"].missing} == {bare_video_id, no_summary_id}
    assert {item.id for item in by_kind["srt"].missing} == {transcript_only_id, bare_video_id, no_summary_id}
    assert {item.id for item in by_kind["knowledge-cards"].missing} == {transcript_only_id, bare_video_id, no_summary_id}
    assert {item.id for item in by_kind["mindmaps"].missing} == {transcript_only_id, bare_video_id, no_summary_id}
    assert [item.available for item in availability] == [2, 1, 1, 1]


def test_availability_without_artifacts_reports_every_video_missing(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video

    availability = ExportSeriesArchive(workspace).availability(series_id)

    assert [item.available for item in availability] == [0, 0, 0, 0]
    assert all(len(item.missing) == 1 and item.missing[0].id == video_id for item in availability)


class _PerVideoReader:
    """隐藏批量存在性能力，让可用性判断退回逐视频探针。"""

    def __init__(self, workspace) -> None:
        self._workspace = workspace

    def __getattr__(self, name):
        if name == "get_series_artifact_presence":
            raise AttributeError(name)
        return getattr(self._workspace, name)


def test_series_artifact_presence_matches_per_video_probes(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    transcript_only_id = control.create_video(series_id=series_id, title="Transcript Only", source_kind="local")
    bare_video_id = control.create_video(series_id=series_id, title="Bare", source_kind="local")
    _seed_full_video(mysql_sessions, video_id=video_id)
    _seed_transcript_without_segments(mysql_sessions, video_id=transcript_only_id)

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        presence = workspace.get_series_artifact_presence(series_id)
    finally:
        stop()

    assert len(_selects(statements)) == 1
    assert set(presence) == {video_id, transcript_only_id, bare_video_id}
    for target in (video_id, transcript_only_id, bare_video_id):
        tools = workspace.get_video_workspace_tools(series_id, target)
        flags = presence[target]
        assert flags["has_summary"] == tools.overview.generated
        assert flags["has_cards"] == tools.knowledge_cards.generated
        assert flags["has_mindmap"] == tools.mindmap.generated
        assert flags["has_transcript"] == workspace.has_video_transcript(series_id, target)
        transcript = workspace.get_video_transcript(series_id, target)
        assert flags["has_transcript_segments"] == bool(transcript and transcript.segments)


def test_availability_uses_the_batch_presence_probe_and_matches_the_per_video_path(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    transcript_only_id = control.create_video(series_id=series_id, title="Transcript Only", source_kind="local")
    control.create_video(series_id=series_id, title="Bare", source_kind="local")
    _seed_full_video(mysql_sessions, video_id=video_id)
    _seed_transcript_without_segments(mysql_sessions, video_id=transcript_only_id)

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        availability = ExportSeriesArchive(workspace).availability(series_id)
    finally:
        stop()

    assert len(_selects(statements)) == 2
    reference = ExportSeriesArchive(_PerVideoReader(workspace)).availability(series_id)
    assert [
        (item.kind, item.available, item.total, [missing.id for missing in item.missing])
        for item in availability
    ] == [
        (item.kind, item.available, item.total, [missing.id for missing in item.missing])
        for item in reference
    ]

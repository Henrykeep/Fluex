"""Agent 系列全文上下文按系列批量读取总结与转写，查询数与视频数无关。"""

import json

from sqlalchemy import event, text

from backend.agent_graph.runtime.nodes import _build_full_series_context_items
from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence import sql_video_workspace
from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository


def _seed_ready(mysql_sessions, *, video_id: str, sentence: str) -> None:
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO summaries (video_id,content_version,title,markdown,payload,content_format_version)
            VALUES (:video,1,'Video','# Video',:payload,1)"""),
            {"video": video_id, "payload": json.dumps({"one_sentence_summary": sentence})})
        session.execute(text("INSERT INTO transcripts (video_id,content_version,language,source_type) VALUES (:video,1,'zh','asr')"),
            {"video": video_id})
        session.execute(text("""INSERT INTO transcript_segments (id,video_id,content_version,ordinal,start_ms,end_ms,text)
            VALUES (:id,:video,1,0,0,2000,:text)"""),
            {"id": new_ulid(), "video": video_id, "text": f"{sentence} words"})


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _selects(statements):
    return [item for item in statements if item.lstrip().upper().startswith("SELECT")]


class _PerVideoReader:
    """隐藏批量能力，让上下文构建退回逐视频读取。"""

    def __init__(self, workspace):
        self._workspace = workspace

    def __getattr__(self, name):
        if name == "get_series_summary_transcript":
            raise AttributeError(name)
        return getattr(self._workspace, name)


def test_series_summary_transcript_batch_matches_individual_reads(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    second_id = control.create_video(series_id=series_id, title="Second", source_kind="local")
    _seed_ready(mysql_sessions, video_id=video_id, sentence="First.")
    _seed_ready(mysql_sessions, video_id=second_id, sentence="Second.")

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        batch = workspace.get_series_summary_transcript(series_id)
    finally:
        stop()

    assert len(_selects(statements)) == 2
    assert set(batch) == {video_id, second_id}
    for target in (video_id, second_id):
        assert batch[target]["summary"] == workspace.get_video_summary_context(series_id, target)
        assert batch[target]["transcript"] == workspace.get_video_transcript(series_id, target)


def test_full_series_context_uses_two_batch_reads_and_matches_per_video_path(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    second_id = control.create_video(series_id=series_id, title="Second", source_kind="local")
    _seed_ready(mysql_sessions, video_id=video_id, sentence="First.")
    _seed_ready(mysql_sessions, video_id=second_id, sentence="Second.")
    series = workspace.get_series(series_id)

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        items = _build_full_series_context_items(
            workspace=workspace,
            state={"series_id": series_id, "video_id": "", "user_message": "hi"},
            series_id=series_id,
            series=series,
        )
    finally:
        stop()

    # header + 分片两条 SELECT；series 由调用方传入，不再读取卡片。
    assert len(_selects(statements)) == 2
    reference = _build_full_series_context_items(
        workspace=_PerVideoReader(workspace),
        state={"series_id": series_id, "video_id": "", "user_message": "hi"},
        series_id=series_id,
        series=series,
    )
    assert items == reference
    assert [item["source_type"] for item in items] == [
        "summary_global",
        "transcript_full",
        "summary_global",
        "transcript_full",
    ]


def test_full_series_context_skips_unprocessed_videos(stored_video, mysql_sessions, monkeypatch):
    """批量读取只限定已处理视频：未处理视频的分片与版本观察都不应被触碰。"""
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    transcript_only_id = control.create_video(series_id=series_id, title="Transcript Only", source_kind="local")
    _seed_ready(mysql_sessions, video_id=video_id, sentence="First.")
    with mysql_sessions.begin() as session:
        session.execute(text("INSERT INTO transcripts (video_id,content_version,language,source_type) VALUES (:video,1,'zh','asr')"),
            {"video": transcript_only_id})
        session.execute(text("""INSERT INTO transcript_segments (id,video_id,content_version,ordinal,start_ms,end_ms,text)
            VALUES (:id,:video,1,:ordinal,:start,:end,:text)"""),
            [{"id": new_ulid(), "video": transcript_only_id, "ordinal": ordinal,
              "start": ordinal * 1000, "end": (ordinal + 1) * 1000, "text": f"pending {ordinal}"}
             for ordinal in range(50)])
    series = workspace.get_series(series_id)
    observed: list[str] = []
    monkeypatch.setattr(sql_video_workspace, "observe_video_version",
        lambda observed_video, version: observed.append(observed_video))

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        items = _build_full_series_context_items(
            workspace=workspace,
            state={"series_id": series_id, "video_id": "", "user_message": "hi"},
            series_id=series_id,
            series=series,
        )
    finally:
        stop()

    # 只读取已处理视频：header + 分片两条 SELECT，与未处理视频的分片数量无关。
    assert len(_selects(statements)) == 2
    assert set(observed) == {video_id}
    assert [item["video_id"] for item in items] == [video_id, video_id]
    assert set(workspace.get_series_summary_transcript(series_id, video_ids=[video_id])) == {video_id}
    reference = _build_full_series_context_items(
        workspace=_PerVideoReader(workspace),
        state={"series_id": series_id, "video_id": "", "user_message": "hi"},
        series_id=series_id,
        series=series,
    )
    assert items == reference


def test_full_series_context_skips_reads_when_no_video_is_processed(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    with mysql_sessions.begin() as session:
        session.execute(text("INSERT INTO transcripts (video_id,content_version,language,source_type) VALUES (:video,1,'zh','asr')"),
            {"video": video_id})
    series = workspace.get_series(series_id)

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        items = _build_full_series_context_items(
            workspace=workspace,
            state={"series_id": series_id, "video_id": "", "user_message": "hi"},
            series_id=series_id,
            series=series,
        )
    finally:
        stop()

    assert items == []
    assert _selects(statements) == []

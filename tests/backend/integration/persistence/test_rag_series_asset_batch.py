"""RAG 索引构建按系列批量读取制品，查询数与视频数量无关。"""

import json
from datetime import datetime

from sqlalchemy import event, text

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence import sql_video_workspace
from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository
from backend.video_summary.infrastructure.rag.agent_memory.retrieval import _build_signatures_and_documents

_PAYLOAD = {
    "one_sentence_summary": "One line.",
    "chapters": [
        {
            "title": "Chapter A",
            "summary": "Body A",
            "start_seconds": 0,
            "end_seconds": 2,
            "image_filename": "chapter-01.jpg",
        }
    ],
}


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _selects(statements):
    return [item for item in statements if item.lstrip().upper().startswith("SELECT")]


def _seed_full(mysql_sessions, *, video_id: str) -> None:
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO summaries (video_id,content_version,title,markdown,payload,content_format_version)
            VALUES (:video,1,'Summary Title','# Summary',:payload,1)"""),
            {"video": video_id, "payload": json.dumps(_PAYLOAD)})
        session.execute(text("INSERT INTO transcripts (video_id,content_version,language,source_type) VALUES (:video,1,'zh','asr')"),
            {"video": video_id})
        for ordinal, start in ((0, 0), (1, 2000)):
            session.execute(text("""INSERT INTO transcript_segments (id,video_id,content_version,ordinal,start_ms,end_ms,text)
                VALUES (:id,:video,1,:ordinal,:start,:end,:text)"""),
                {"id": new_ulid(), "video": video_id, "ordinal": ordinal, "start": start,
                 "end": start + 2000, "text": f"segment {ordinal}"})
        for ordinal, title in ((0, "First"), (1, "Second")):
            session.execute(text("""INSERT INTO knowledge_cards (id,video_id,ordinal,title,kind,summary,details,tags,keywords,related_card_ids)
                VALUES (:id,:video,:ordinal,:title,'concept',:summary,:details,:tags,:keywords,:related)"""),
                {"id": new_ulid(), "video": video_id, "ordinal": ordinal, "title": title,
                 "summary": f"{title} summary", "details": f"{title} details",
                 "tags": json.dumps([]), "keywords": json.dumps([]), "related": json.dumps([])})
        for title, updated in (("Earlier", datetime(2024, 1, 1, 12, 0, 0)), ("Later", datetime(2024, 1, 2, 12, 0, 0))):
            session.execute(text("""INSERT INTO notes (id,video_id,title,content,source,row_version,created_at,updated_at)
                VALUES (:id,:video,:title,:content,'manual',1,:updated,:updated)"""),
                {"id": new_ulid(), "video": video_id, "title": title, "content": f"{title} content", "updated": updated})
        session.execute(text("""INSERT INTO ai_summaries (video_id,title,content,citations,status,created_at,updated_at)
            VALUES (:video,'AI Title','AI content',:citations,'ready',NOW(),NOW())"""),
            {"video": video_id, "citations": json.dumps([])})
        for ordinal, timestamp in ((0, 500), (1, 1500)):
            session.execute(text("INSERT INTO ai_summary_visual_evidence (id,video_id,ordinal,timestamp_ms,text) VALUES (:id,:video,:ordinal,:timestamp,:text)"),
                {"id": new_ulid(), "video": video_id, "ordinal": ordinal, "timestamp": timestamp, "text": f"frame {ordinal}"})


def _seed_transcript_only(mysql_sessions, *, video_id: str) -> None:
    with mysql_sessions.begin() as session:
        session.execute(text("INSERT INTO transcripts (video_id,content_version,language,source_type) VALUES (:video,1,'zh','asr')"),
            {"video": video_id})
        session.execute(text("""INSERT INTO transcript_segments (id,video_id,content_version,ordinal,start_ms,end_ms,text)
            VALUES (:id,:video,1,0,0,1000,'only words')"""),
            {"id": new_ulid(), "video": video_id})


class _PerVideoReader:
    """隐藏批量读取能力，让检索模块退回逐视频读取。"""

    def __init__(self, workspace) -> None:
        self._workspace = workspace

    def __getattr__(self, name):
        if name == "get_series_video_assets":
            raise AttributeError(name)
        return getattr(self._workspace, name)


def test_series_asset_batch_matches_individual_getters(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    transcript_only_id = control.create_video(series_id=series_id, title="Transcript Only", source_kind="local")
    bare_id = control.create_video(series_id=series_id, title="Bare", source_kind="local")
    _seed_full(mysql_sessions, video_id=video_id)
    _seed_transcript_only(mysql_sessions, video_id=transcript_only_id)

    assets = workspace.get_series_video_assets(series_id)

    assert set(assets) == {video_id, transcript_only_id, bare_id}
    for target in (video_id, transcript_only_id, bare_id):
        assert assets[target]["summary"] == workspace.get_video_summary(series_id, target)
        assert assets[target]["transcript"] == workspace.get_video_transcript(series_id, target)
        assert assets[target]["notes"] == workspace.get_video_notes(series_id, target)
        assert assets[target]["knowledge_cards"] == workspace.get_video_knowledge_cards(series_id, target)
        assert assets[target]["visual_evidence"] is None
        assert assets[target]["ai_summary"] == workspace.get_video_ai_summary(series_id, target)
        assert assets[target]["ai_summary_visual_evidence"] == workspace.get_video_ai_summary_visual_evidence(series_id, target)


def test_series_asset_batch_reads_a_constant_number_of_queries(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    transcript_only_id = control.create_video(series_id=series_id, title="Transcript Only", source_kind="local")
    control.create_video(series_id=series_id, title="Bare", source_kind="local")
    _seed_full(mysql_sessions, video_id=video_id)
    _seed_transcript_only(mysql_sessions, video_id=transcript_only_id)

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        workspace.get_series_video_assets(series_id)
    finally:
        stop()

    assert len(_selects(statements)) == 6


def test_series_asset_batch_keeps_the_payload_off_the_segment_query(stored_video, mysql_sessions):
    """分片行只取时间与文本：总结 payload 不会随分片数量逐行复制。"""
    workspace, series_id, video_id = stored_video
    payload = {
        "chapters": [
            {
                "title": "Chapter A",
                "summary": "长" * 10_000,
                "start_seconds": 0,
                "end_seconds": 3000,
                "image_filename": "chapter-01.jpg",
            }
        ]
    }
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO summaries (video_id,content_version,title,markdown,payload,content_format_version)
            VALUES (:video,1,'Summary Title','# Summary',:payload,1)"""),
            {"video": video_id, "payload": json.dumps(payload)})
        session.execute(text("""INSERT INTO transcript_segments (id,video_id,content_version,ordinal,start_ms,end_ms,text)
            VALUES (:id,:video,1,:ordinal,:start,:end,:text)"""),
            [{"id": new_ulid(), "video": video_id, "ordinal": ordinal,
              "start": ordinal * 2000, "end": (ordinal + 1) * 2000, "text": f"segment {ordinal}"}
             for ordinal in range(1000)])

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        assets = workspace.get_series_video_assets(series_id)
    finally:
        stop()

    selects = _selects(statements)
    assert len(selects) == 6
    segment_select = next(item for item in selects if "JOIN transcript_segments" in item)
    assert "summary_payload" not in segment_select
    assert "su.payload" not in segment_select
    header_select = next(item for item in selects if "LEFT JOIN summaries" in item)
    assert "su.payload" in header_select
    segments = assets[video_id]["summary"].summary["chapters"][0]["transcript_segments"]
    assert [segment["text"] for segment in segments] == [f"segment {index}" for index in range(1000)]


def test_transcript_observation_uses_the_transcript_content_version(stored_video, mysql_sessions, monkeypatch):
    """转写按 transcripts.content_version 观察，与 get_video_transcript 保持一致。"""
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    transcript_only_id = control.create_video(series_id=series_id, title="Transcript Only", source_kind="local")
    with mysql_sessions.begin() as session:
        session.execute(text("UPDATE videos SET content_version=0 WHERE id=:video"), {"video": transcript_only_id})
    _seed_transcript_only(mysql_sessions, video_id=transcript_only_id)

    observed = []
    monkeypatch.setattr(sql_video_workspace, "observe_video_version",
        lambda observed_video, version: observed.append((observed_video, version)))

    assets = workspace.get_series_video_assets(series_id)

    assert assets[transcript_only_id]["transcript"] is not None
    assert observed == [(transcript_only_id, 1)]


def test_index_build_uses_the_batch_reader_and_matches_the_per_video_path(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    transcript_only_id = control.create_video(series_id=series_id, title="Transcript Only", source_kind="local")
    control.create_video(series_id=series_id, title="Bare", source_kind="local")
    _seed_full(mysql_sessions, video_id=video_id)
    _seed_transcript_only(mysql_sessions, video_id=transcript_only_id)

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        signatures, documents = _build_signatures_and_documents(workspace)
    finally:
        stop()

    # list_series 1 条 + 批量制品 6 条，与视频数量无关。
    assert len(_selects(statements)) == 7
    reference_signatures, reference_documents = _build_signatures_and_documents(_PerVideoReader(workspace))
    assert signatures == reference_signatures
    assert documents == reference_documents
    assert signatures[series_id]

"""系列导出打包按系列批量读取总结与转写，查询数与视频数无关。"""

import json
from io import BytesIO
from zipfile import ZipFile

from sqlalchemy import event, text

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository
from backend.video_summary.library.usecases import ExportSeriesArchive


def _seed_ready(mysql_sessions, *, video_id: str, sentence: str) -> None:
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO summaries (video_id,content_version,title,markdown,payload,content_format_version)
            VALUES (:video,1,:title,'# Video',:payload,1)"""),
            {"video": video_id, "title": sentence, "payload": json.dumps({
                "title": sentence,
                "core_problem": "Why?",
                "key_takeaways": ["K1"],
                "chapters": [],
            })})
        session.execute(text("INSERT INTO transcripts (video_id,content_version,language,source_type) VALUES (:video,1,'zh','asr')"),
            {"video": video_id})
        session.execute(text("""INSERT INTO transcript_segments (id,video_id,content_version,ordinal,start_ms,end_ms,text)
            VALUES (:id,:video,1,0,0,2000,:text)"""),
            {"id": new_ulid(), "video": video_id, "text": f"{sentence} words"})


def _seed_cards(mysql_sessions, *, video_id: str, title: str, ordinal: int = 0) -> None:
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO knowledge_cards (id,video_id,ordinal,title,kind,summary,details,tags,keywords,related_card_ids)
            VALUES (:id,:video,:ordinal,:title,'method','Summary','Details',:tags,:keywords,:related)"""),
            {"id": new_ulid(), "video": video_id, "title": title, "ordinal": ordinal,
             "tags": json.dumps([]), "keywords": json.dumps([]), "related": json.dumps([])})


def _seed_mindmap(mysql_sessions, *, video_id: str, title: str) -> None:
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO mindmaps (id,video_id,content_version,title,payload,row_version)
            VALUES (:id,:video,1,'Mindmap',:payload,1)"""),
            {"id": new_ulid(), "video": video_id,
             "payload": json.dumps({"title": title, "summary": "", "children": []})})


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _selects(statements):
    return [item for item in statements if item.lstrip().upper().startswith("SELECT")]


def _entries(archive) -> dict[str, bytes]:
    with ZipFile(BytesIO(archive.content)) as bundle:
        return {name: bundle.read(name) for name in bundle.namelist()}


_BATCH_READERS = {
    "get_series_summary_transcript",
    "get_series_video_knowledge_cards",
    "get_series_video_mindmaps",
}


class _PerVideoReader:
    """隐藏批量能力，让导出退回逐视频读取。"""

    def __init__(self, workspace):
        self._workspace = workspace

    def __getattr__(self, name):
        if name in _BATCH_READERS:
            raise AttributeError(name)
        return getattr(self._workspace, name)


class _RecordingBatchReader:
    """记录批量读取的入参，其余能力透传。"""

    def __init__(self, workspace):
        self._workspace = workspace
        self.batch_calls: list[tuple[str, list[str]]] = []
        self.kind_batch_calls: list[tuple[str, str, list[str]]] = []

    def __getattr__(self, name):
        return getattr(self._workspace, name)

    def get_series_summary_transcript(self, series_id, video_ids=None):
        self.batch_calls.append((series_id, list(video_ids or [])))
        return self._workspace.get_series_summary_transcript(series_id, video_ids=video_ids)

    def get_series_video_knowledge_cards(self, series_id, video_ids=None):
        self.kind_batch_calls.append(("knowledge-cards", series_id, list(video_ids or [])))
        return self._workspace.get_series_video_knowledge_cards(series_id, video_ids=video_ids)

    def get_series_video_mindmaps(self, series_id, video_ids=None):
        self.kind_batch_calls.append(("mindmaps", series_id, list(video_ids or [])))
        return self._workspace.get_series_video_mindmaps(series_id, video_ids=video_ids)


def test_mixed_export_uses_two_batch_reads_and_matches_the_per_video_path(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    second_id = control.create_video(series_id=series_id, title="Second", source_kind="local")
    third_id = control.create_video(series_id=series_id, title="Third", source_kind="local")
    _seed_ready(mysql_sessions, video_id=video_id, sentence="First.")
    _seed_ready(mysql_sessions, video_id=second_id, sentence="Second.")
    _seed_ready(mysql_sessions, video_id=third_id, sentence="Third.")

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        archive = ExportSeriesArchive(workspace).run(series_id, "mixed")
    finally:
        stop()

    # get_series 1 条 + 总结/转写批量 2 条，与视频数量无关（逐视频路径为 2N+1）。
    assert len(_selects(statements)) == 3
    entries = _entries(archive)
    assert len(entries) == 3
    reference = ExportSeriesArchive(_PerVideoReader(workspace)).run(series_id, "mixed")
    assert entries == _entries(reference)


def test_srt_export_uses_the_series_batch_and_matches_the_per_video_path(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    second_id = control.create_video(series_id=series_id, title="Second", source_kind="local")
    third_id = control.create_video(series_id=series_id, title="Third", source_kind="local")
    _seed_ready(mysql_sessions, video_id=video_id, sentence="First.")
    _seed_ready(mysql_sessions, video_id=second_id, sentence="Second.")
    _seed_ready(mysql_sessions, video_id=third_id, sentence="Third.")

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        archive = ExportSeriesArchive(workspace).run(series_id, "srt")
    finally:
        stop()

    # 逐视频路径每视频 1 条转写查询（1+N），批量路径固定 3 条。
    assert len(_selects(statements)) == 3
    assert _entries(archive) == _entries(ExportSeriesArchive(_PerVideoReader(workspace)).run(series_id, "srt"))


def test_mixed_export_skips_transcript_only_videos_like_the_per_video_path(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    transcript_only_id = control.create_video(series_id=series_id, title="Transcript Only", source_kind="local")
    _seed_ready(mysql_sessions, video_id=video_id, sentence="First.")
    with mysql_sessions.begin() as session:
        session.execute(text("INSERT INTO transcripts (video_id,content_version,language,source_type) VALUES (:video,1,'zh','asr')"),
            {"video": transcript_only_id})
        session.execute(text("""INSERT INTO transcript_segments (id,video_id,content_version,ordinal,start_ms,end_ms,text)
            VALUES (:id,:video,1,0,0,2000,'pending words')"""),
            {"id": new_ulid(), "video": transcript_only_id})

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        archive = ExportSeriesArchive(workspace).run(series_id, "mixed")
    finally:
        stop()

    # 无总结的视频两边都跳过：批量 pair 存在但 summary 为 None，不误判为可导出。
    assert len(_selects(statements)) == 3
    entries = _entries(archive)
    assert list(entries) == ["01-Video-AI概括混合.md"]
    reference = ExportSeriesArchive(_PerVideoReader(workspace)).run(series_id, "mixed")
    assert entries == _entries(reference)


def test_export_batch_requests_only_the_selected_videos(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    second_id = control.create_video(series_id=series_id, title="Second", source_kind="local")
    _seed_ready(mysql_sessions, video_id=video_id, sentence="First.")
    _seed_ready(mysql_sessions, video_id=second_id, sentence="Second.")
    reader = _RecordingBatchReader(workspace)

    archive = ExportSeriesArchive(reader).run(series_id, "mixed", video_ids=[second_id])

    assert reader.batch_calls == [(series_id, [second_id])]
    assert list(_entries(archive)) == ["02-Second-AI概括混合.md"]


def test_knowledge_cards_export_uses_the_series_batch_and_matches_the_per_video_path(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    second_id = control.create_video(series_id=series_id, title="Second", source_kind="local")
    third_id = control.create_video(series_id=series_id, title="Third", source_kind="local")
    _seed_cards(mysql_sessions, video_id=video_id, title="First Card")
    _seed_cards(mysql_sessions, video_id=third_id, title="Third Card")

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        archive = ExportSeriesArchive(workspace).run(series_id, "knowledge-cards")
    finally:
        stop()

    # get_series 1 条 + 卡片批量 1 条，与视频数量无关（逐视频路径为 1+N）。
    assert len(_selects(statements)) == 2
    entries = _entries(archive)
    assert list(entries) == ["01-Video-知识卡片.md", "03-Third-知识卡片.md"]
    reference = ExportSeriesArchive(_PerVideoReader(workspace)).run(series_id, "knowledge-cards")
    assert entries == _entries(reference)


def test_mindmaps_export_uses_the_series_batch_and_matches_the_per_video_path(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    second_id = control.create_video(series_id=series_id, title="Second", source_kind="local")
    _seed_mindmap(mysql_sessions, video_id=second_id, title="Second Root")

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        archive = ExportSeriesArchive(workspace).run(series_id, "mindmaps")
    finally:
        stop()

    # get_series 1 条 + 思维导图批量 1 条，与视频数量无关（逐视频路径为 1+N）。
    assert len(_selects(statements)) == 2
    entries = _entries(archive)
    assert list(entries) == ["02-Second-思维导图.md"]
    reference = ExportSeriesArchive(_PerVideoReader(workspace)).run(series_id, "mindmaps")
    assert entries == _entries(reference)


def test_kind_exports_request_only_the_selected_videos(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    second_id = control.create_video(series_id=series_id, title="Second", source_kind="local")
    _seed_cards(mysql_sessions, video_id=video_id, title="First Card")
    _seed_cards(mysql_sessions, video_id=second_id, title="Second Card")
    _seed_mindmap(mysql_sessions, video_id=video_id, title="First Root")
    _seed_mindmap(mysql_sessions, video_id=second_id, title="Second Root")
    reader = _RecordingBatchReader(workspace)

    cards = ExportSeriesArchive(reader).run(series_id, "knowledge-cards", video_ids=[second_id])
    mindmaps = ExportSeriesArchive(reader).run(series_id, "mindmaps", video_ids=[second_id])

    assert reader.kind_batch_calls == [
        ("knowledge-cards", series_id, [second_id]),
        ("mindmaps", series_id, [second_id]),
    ]
    assert list(_entries(cards)) == ["02-Second-知识卡片.md"]
    assert list(_entries(mindmaps)) == ["02-Second-思维导图.md"]
    # 空列表直接返回空映射，不生成空 IN 的批量查询。
    assert workspace.get_series_video_knowledge_cards(series_id, video_ids=[]) == {}
    assert workspace.get_series_video_mindmaps(series_id, video_ids=[]) == {}


def test_knowledge_cards_export_keeps_the_card_ordinal_order(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    # 乱序插入：ordinal=1 先落库，批量 SQL 仍须按 kc.ordinal 排好。
    _seed_cards(mysql_sessions, video_id=video_id, title="Later Card", ordinal=1)
    _seed_cards(mysql_sessions, video_id=video_id, title="Earlier Card", ordinal=0)

    archive = ExportSeriesArchive(workspace).run(series_id, "knowledge-cards")

    markdown = _entries(archive)["01-Video-知识卡片.md"].decode("utf-8")
    assert markdown.index("Earlier Card") < markdown.index("Later Card")
    reference = ExportSeriesArchive(_PerVideoReader(workspace)).run(series_id, "knowledge-cards")
    assert _entries(archive) == _entries(reference)

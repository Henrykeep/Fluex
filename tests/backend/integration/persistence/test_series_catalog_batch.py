"""系列目录重建按系列批量读取总结，查询数与视频数无关。"""

import json

from sqlalchemy import event, text

from backend.video_summary.infrastructure.persistence import sql_video_workspace
from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository
from backend.video_summary.library.usecases.series_synopsis_generation import build_series_catalog_payload


def _seed_summary(mysql_sessions, *, video_id: str, sentence: str) -> None:
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO summaries (video_id,content_version,title,markdown,payload,content_format_version)
            VALUES (:video,1,'Summary Title','# Summary',:payload,1)"""),
            {"video": video_id, "payload": json.dumps({
                "one_sentence_summary": sentence,
                "chapters": [{"title": f"{sentence} Chapter", "summary": "Body"}],
            })})


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _selects(statements):
    return [item for item in statements if item.lstrip().upper().startswith("SELECT")]


class _PerVideoReader:
    """隐藏批量能力，让目录重建退回逐视频读取。"""

    def __init__(self, workspace):
        self._workspace = workspace

    def __getattr__(self, name):
        if name == "get_series_summary_contexts":
            raise AttributeError(name)
        return getattr(self._workspace, name)


def test_series_summary_contexts_match_individual_reads(stored_video, mysql_sessions, monkeypatch):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    second_id = control.create_video(series_id=series_id, title="Second", source_kind="local")
    bare_id = control.create_video(series_id=series_id, title="Bare", source_kind="local")
    _seed_summary(mysql_sessions, video_id=video_id, sentence="First.")
    _seed_summary(mysql_sessions, video_id=second_id, sentence="Second.")
    observed: list[tuple[str, int]] = []
    monkeypatch.setattr(sql_video_workspace, "observe_video_version",
        lambda observed_video, version: observed.append((observed_video, version)))

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        contexts = workspace.get_series_summary_contexts(series_id)
    finally:
        stop()

    assert len(_selects(statements)) == 1
    assert set(contexts) == {video_id, second_id, bare_id}
    batch_observed = list(observed)
    observed.clear()
    for target in (video_id, second_id, bare_id):
        assert contexts[target] == workspace.get_video_summary_context(series_id, target)
    # 版本观察与逐视频读取同源（videos.content_version），无总结视频不观察。
    assert sorted(observed) == sorted(batch_observed)
    assert {video for video, _ in batch_observed} == {video_id, second_id}


def test_catalog_rebuild_uses_one_batch_read_and_matches_the_per_video_path(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    second_id = control.create_video(series_id=series_id, title="Second", source_kind="local")
    control.create_video(series_id=series_id, title="Bare", source_kind="local")
    _seed_summary(mysql_sessions, video_id=video_id, sentence="First.")
    _seed_summary(mysql_sessions, video_id=second_id, sentence="Second.")

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        catalog = build_series_catalog_payload(workspace, series_id)
    finally:
        stop()

    # get_series 1 条 + 系列总结批量 1 条，与视频数量无关。
    assert len(_selects(statements)) == 2
    reference = build_series_catalog_payload(_PerVideoReader(workspace), series_id)
    assert catalog["videos"] == reference["videos"]
    assert catalog["series_id"] == reference["series_id"]
    by_video = {item["video_id"]: item for item in catalog["videos"]}
    assert by_video[video_id]["title"] == "Summary Title"
    assert by_video[video_id]["one_sentence_summary"] == "First."
    assert by_video[video_id]["chapter_titles"] == ["First. Chapter"]
    assert by_video[second_id]["one_sentence_summary"] == "Second."

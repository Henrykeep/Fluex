"""思维导图与学习计划保存一次读取标题和内容版本。"""

import pytest
from sqlalchemy import event


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def test_save_video_mindmap_reads_title_and_version_once(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        workspace.save_video_mindmap(
            series_id, video_id, mindmap={"id": "root", "title": "Map", "children": []},
        )
    finally:
        stop()

    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 1
    assert "content_version" in selects[0].lower() and "title" in selects[0].lower()
    mindmap = workspace.get_video_mindmap(series_id, video_id)
    assert mindmap is not None and mindmap.title == "Video"


def test_save_video_study_plan_reads_title_and_version_once(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        workspace.save_video_study_plan(
            series_id, video_id, plan={"id": "plan-1", "sessions": []},
        )
    finally:
        stop()

    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 1
    assert "content_version" in selects[0].lower() and "title" in selects[0].lower()
    plan = workspace.get_video_study_plan(series_id, video_id)
    assert plan is not None and plan.get("id") == "plan-1"


def test_save_video_mindmap_rejects_a_missing_video(stored_video):
    workspace, series_id, _video_id = stored_video
    with pytest.raises(ValueError, match="Video does not exist"):
        workspace.save_video_mindmap(series_id, "missing-video", mindmap={"nodes": []})

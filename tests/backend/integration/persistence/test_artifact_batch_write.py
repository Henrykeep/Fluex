"""生成产物批量写入：一次内容版本读取 + 一次插入事务，替代逐文件事务。"""

from __future__ import annotations

import hashlib

import pytest
from PIL import Image
from sqlalchemy import event, text


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _matching(statements, needle):
    return [statement for statement in statements if needle in statement]


def _jpg(path, color):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (16, 9), color).save(path)
    return path


def _artifact_rows(mysql_sessions, video_id):
    with mysql_sessions() as session:
        return session.execute(
            text("SELECT kind,blob_key,sha256,byte_size,media_type,content_version FROM artifacts WHERE video_id=:video ORDER BY created_at,id"),
            {"video": video_id},
        ).mappings().all()


def test_binary_artifacts_commit_with_one_version_read_and_one_insert(stored_video, mysql_sessions, tmp_path):
    workspace, _series_id, video_id = stored_video
    paths = [_jpg(tmp_path / "screenshots" / f"frame-{index}.jpg", (index * 40, 20, 30)) for index in range(3)]
    blob_root = tmp_path / "blobs" / "objects"

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        workspace.save_binary_artifacts(video_id=video_id, kind="screenshot", source_paths=paths)
    finally:
        stop()

    assert len(_matching(statements, "FROM videos")) == 1
    assert _matching(statements, "FROM artifacts") == []
    assert len(_matching(statements, "INSERT INTO artifacts")) == 1
    rows = _artifact_rows(mysql_sessions, video_id)
    assert len(rows) == 3
    assert {row["kind"] for row in rows} == {"screenshot"}
    assert len({row["blob_key"] for row in rows}) == 3
    assert {(row["sha256"], row["byte_size"]) for row in rows} == {
        (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_size) for path in paths
    }
    for row in rows:
        assert row["media_type"] == "image/jpeg"
        assert blob_root.joinpath(*row["blob_key"].split("/")).is_file()


def test_binary_artifacts_empty_selection_does_not_touch_database(stored_video, mysql_sessions, tmp_path):
    workspace, _series_id, video_id = stored_video

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        workspace.save_binary_artifacts(video_id=video_id, kind="screenshot", source_paths=[])
    finally:
        stop()

    assert statements == []

    not_jpeg = tmp_path / "frame.webp"
    not_jpeg.write_bytes(b"not an image")
    with pytest.raises(ValueError):
        workspace.save_binary_artifacts(video_id=video_id, kind="screenshot", source_paths=[not_jpeg])
    with pytest.raises(LookupError):
        workspace.save_binary_artifacts(video_id="missing-video", kind="screenshot", source_paths=[_jpg(tmp_path / "frame.jpg", (1, 2, 3))])


def test_generated_artifacts_dedupe_by_blob_key_in_one_insert(stored_video, mysql_sessions, tmp_path):
    workspace, _series_id, video_id = stored_video
    first = _jpg(tmp_path / "pool-a" / "frame.jpg", (10, 20, 30))
    duplicate = _jpg(tmp_path / "pool-b" / "frame.jpg", (10, 20, 30))

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        keys = workspace.save_generated_artifacts(
            video_id=video_id, kind="visual_frame", source_paths=[first, duplicate], media_type="image/jpeg"
        )
    finally:
        stop()

    assert len(keys) == 1
    assert len(_matching(statements, "FROM videos")) == 1
    assert len(_matching(statements, "FROM artifacts")) == 1
    assert len(_matching(statements, "INSERT INTO artifacts")) == 1
    assert len(_artifact_rows(mysql_sessions, video_id)) == 1

    # 已存在的同键不再插入：一次存在性查询、零插入事务。
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        workspace.save_generated_artifacts(
            video_id=video_id, kind="visual_frame", source_paths=[first], media_type="image/jpeg"
        )
    finally:
        stop()

    assert len(_matching(statements, "FROM artifacts")) == 1
    assert _matching(statements, "INSERT INTO artifacts") == []
    assert len(_artifact_rows(mysql_sessions, video_id)) == 1

    # 内容不同的文件仍各自落一行，并且共享同一次插入事务。
    unique = _jpg(tmp_path / "pool-c" / "frame.jpg", (200, 0, 0))
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        workspace.save_generated_artifacts(
            video_id=video_id, kind="visual_frame", source_paths=[first, unique], media_type="image/jpeg"
        )
    finally:
        stop()

    assert len(_matching(statements, "INSERT INTO artifacts")) == 1
    assert len(_artifact_rows(mysql_sessions, video_id)) == 2


def test_generated_artifacts_local_validation_never_opens_the_session_factory(stored_video, tmp_path, monkeypatch):
    workspace, _series_id, video_id = stored_video
    calls: list[str] = []

    class _CountingSessions:
        def __init__(self, inner):
            self._inner = inner

        def begin(self):
            calls.append("begin")
            return self._inner.begin()

        def __call__(self):
            calls.append("call")
            return self._inner()

    monkeypatch.setattr(workspace, "_sessions", _CountingSessions(workspace._sessions))

    # 空批次直接返回；非法本地路径在触库前抛错：都不应获取连接或开启事务。
    assert workspace.save_generated_artifacts(
        video_id=video_id, kind="visual_frame", source_paths=[], media_type="image/jpeg"
    ) == []
    with pytest.raises(ValueError):
        workspace.save_generated_artifacts(
            video_id=video_id, kind="visual_frame", source_paths=[tmp_path / "missing.jpg"], media_type="image/jpeg"
        )
    assert calls == []

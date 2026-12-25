"""课件幻灯片落库：整批共享一次版本读取、存在性查询与插入事务，而非逐页事务。"""

import hashlib

from sqlalchemy import event, text


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _matching(statements, needle):
    return [statement for statement in statements if needle in statement]


def _slides(directory, count):
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for index in range(count):
        path = directory / f"slide-{index + 1:03d}-{(index + 1) * 10000}.webp"
        path.write_bytes(b"WEBP-" + bytes([index]) * 32)
        paths.append(path)
    return paths


def _deck(paths):
    return {"title": "第一课", "slides": [{"image_filename": path.name} for path in paths]}


def _expected_key(video_id, path):
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return f"artifacts/{video_id}/courseware_slide/{digest}/{path.name}"


def _artifact_rows(mysql_sessions, video_id):
    with mysql_sessions() as session:
        return session.execute(
            text("SELECT kind,blob_key,sha256,byte_size,media_type FROM artifacts WHERE video_id=:video"),
            {"video": video_id},
        ).mappings().all()


def _blob_path(tmp_path, blob_key):
    return tmp_path / "blobs" / "objects" / blob_key


def test_courseware_slides_commit_with_constant_queries(stored_video, mysql_sessions, tmp_path):
    workspace, series_id, video_id = stored_video
    slides = _slides(tmp_path / "out", 3)

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        result = workspace.save_video_courseware(series_id, video_id, deck=_deck(slides), slide_files=slides)
    finally:
        stop()

    assert result is not None
    assert result["slide_count"] == 3
    # 与页数无关：标题 1 + 版本 2 + 回读 2 次视频查询；旧行读取、删除、批内存在性各 1。
    assert len(_matching(statements, "FROM videos")) == 5
    assert len(_matching(statements, "FROM artifacts")) == 3
    assert len(_matching(statements, "INSERT INTO artifacts")) == 1
    rows = _artifact_rows(mysql_sessions, video_id)
    assert {row["kind"] for row in rows} == {"courseware_slide"}
    assert {row["blob_key"] for row in rows} == {_expected_key(video_id, path) for path in slides}
    assert {(row["sha256"], row["byte_size"]) for row in rows} == {
        (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_size) for path in slides
    }
    for row in rows:
        assert row["media_type"] == "image/webp"
        assert _blob_path(tmp_path, row["blob_key"]).is_file()


def test_courseware_reextract_keeps_identical_slide_blobs(stored_video, mysql_sessions, tmp_path):
    workspace, series_id, video_id = stored_video
    slides = _slides(tmp_path / "out", 3)
    deck = _deck(slides)
    workspace.save_video_courseware(series_id, video_id, deck=deck, slide_files=slides)
    first_keys = {row["blob_key"] for row in _artifact_rows(mysql_sessions, video_id)}

    # 原样重抽：查询数保持常数，同内容 blob 不删除，行键不变。
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        workspace.save_video_courseware(series_id, video_id, deck=deck, slide_files=slides)
    finally:
        stop()

    assert len(_matching(statements, "FROM videos")) == 5
    assert len(_matching(statements, "FROM artifacts")) == 3
    assert len(_matching(statements, "INSERT INTO artifacts")) == 1
    assert {row["blob_key"] for row in _artifact_rows(mysql_sessions, video_id)} == first_keys
    for key in first_keys:
        assert _blob_path(tmp_path, key).is_file()

    # 仅替换一页：旧页 blob 删除，其余页 blob 保留，新页落一行。
    replacement = tmp_path / "next" / "slide-002-99999.webp"
    replacement.parent.mkdir()
    replacement.write_bytes(b"WEBP-REPLACED")
    replaced_key = _expected_key(video_id, slides[1])
    new_slides = [slides[0], replacement, slides[2]]
    workspace.save_video_courseware(series_id, video_id, deck=_deck(new_slides), slide_files=new_slides)

    keys = {row["blob_key"] for row in _artifact_rows(mysql_sessions, video_id)}
    assert keys == {_expected_key(video_id, path) for path in new_slides}
    assert not _blob_path(tmp_path, replaced_key).exists()
    assert _blob_path(tmp_path, _expected_key(video_id, slides[0])).is_file()
    assert _blob_path(tmp_path, _expected_key(video_id, slides[2])).is_file()
    assert _blob_path(tmp_path, _expected_key(video_id, replacement)).is_file()

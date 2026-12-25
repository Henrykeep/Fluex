"""系列源媒体可用性批量探针：一次 SELECT，只检查调用方指定的视频。"""

import hashlib

from sqlalchemy import event, text

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository
from backend.video_summary.infrastructure.persistence.models import ExternalMediaReference
from backend.video_summary.library.usecases import GetVideoSource


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _selects(statements):
    return [item for item in statements if item.lstrip().upper().startswith("SELECT")]


def _seed_blob_media(mysql_sessions, *, video_id: str, blob_bytes: bytes) -> None:
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO media_objects (id,video_id,blob_key,media_type,byte_size,sha256,state)
            VALUES (:id,:video,:key,'video/mp4',:size,:sha,'ready')"""),
            {"id": new_ulid(), "video": video_id, "key": f"seeded/{video_id}.bin",
             "size": len(blob_bytes), "sha": hashlib.sha256(blob_bytes).hexdigest()})


def _write_blob(tmp_path, *, video_id: str, blob_bytes: bytes) -> None:
    path = tmp_path / "blobs" / "objects" / "seeded" / f"{video_id}.bin"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(blob_bytes)


class _RecordingBlobStore:
    """记录 read_path 的整文件校验调用，其余能力透传。"""

    def __init__(self, inner):
        self._inner = inner
        self.read_keys: list[str] = []

    def read_path(self, reference):
        self.read_keys.append(reference.key)
        return self._inner.read_path(reference)

    def __getattr__(self, name):
        return getattr(self._inner, name)


class _PerVideoWorkspace:
    """隐藏批量能力，让用例退回逐视频读取。"""

    def __init__(self, workspace):
        self._workspace = workspace

    def __getattr__(self, name):
        if name == "get_series_video_source_presence":
            raise AttributeError(name)
        return getattr(self._workspace, name)


def test_series_source_presence_all_visible_matches_per_video_get_video_source(stored_video, mysql_sessions, tmp_path):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    missing_external_id = control.create_video(series_id=series_id, title="Missing External", source_kind="local")
    gone = tmp_path / "gone.mp4"
    gone.write_bytes(b"gone")
    with mysql_sessions.begin() as session:
        session.add(ExternalMediaReference(video_id=missing_external_id, source_path=str(gone)))
    gone.unlink()
    blob_id = control.create_video(series_id=series_id, title="Blob", source_kind="local")
    _seed_blob_media(mysql_sessions, video_id=blob_id, blob_bytes=b"blob media")
    _write_blob(tmp_path, video_id=blob_id, blob_bytes=b"blob media")
    bare_id = control.create_video(series_id=series_id, title="Bare", source_kind="local")

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        presence = workspace.get_series_video_source_presence(series_id)
    finally:
        stop()

    # video_ids=None 才覆盖全部可见视频；其余判断是本地文件检查。
    assert len(_selects(statements)) == 1
    assert presence == {video_id: True, missing_external_id: False, blob_id: True, bare_id: False}
    assert workspace.get_series_video_source_presence("missing-series") == {}
    # 批量结果与逐视频 get_video_source 的 None 判断逐项一致。
    reference = GetVideoSource(_PerVideoWorkspace(workspace))
    assert presence == {
        item: reference.run(series_id, item) is not None
        for item in (video_id, missing_external_id, blob_id, bare_id)
    }


def test_get_video_source_run_series_reads_only_the_requested_videos(stored_video, mysql_sessions, tmp_path):
    workspace, series_id, _ = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    selected_id = control.create_video(series_id=series_id, title="Selected", source_kind="local")
    _seed_blob_media(mysql_sessions, video_id=selected_id, blob_bytes=b"selected media")
    _write_blob(tmp_path, video_id=selected_id, blob_bytes=b"selected media")
    # 未选中视频的 blob 文件缺失：若探针扩大到全系列，会对它做整文件校验并
    # 出现在结果里。
    unselected_id = control.create_video(series_id=series_id, title="Unselected", source_kind="local")
    _seed_blob_media(mysql_sessions, video_id=unselected_id, blob_bytes=b"missing media")
    spy = _RecordingBlobStore(workspace._blobs)
    workspace._blobs = spy

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        presence = GetVideoSource(workspace).run_series(series_id, [selected_id])
    finally:
        stop()

    # 一次 SELECT，且只查询/校验传入的视频。
    assert len(_selects(statements)) == 1
    assert presence == {selected_id: True}
    assert spy.read_keys == [f"seeded/{selected_id}.bin"]
    # 显式空列表直接返回，不发起查询。
    statements.clear()
    assert workspace.get_series_video_source_presence(series_id, video_ids=[]) == {}
    assert statements == []


def test_get_video_source_run_series_uses_the_batch_probe(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    bare_id = control.create_video(series_id=series_id, title="Bare", source_kind="local")

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        presence = GetVideoSource(workspace).run_series(series_id, [video_id, bare_id])
    finally:
        stop()

    assert len(_selects(statements)) == 1
    assert presence == {video_id: True, bare_id: False}
    # 空入参不做任何查询。
    statements.clear()
    assert GetVideoSource(workspace).run_series(series_id, []) == {}
    assert statements == []

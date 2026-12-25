"""RAG 签名按工作区批量读取制品：查询数与系列数量无关。"""

from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository
from backend.video_summary.infrastructure.rag.agent_memory.retrieval import (
    _build_documents,
    _build_series_signatures,
    _build_signatures_and_documents,
)
from tests.backend.integration.persistence.test_rag_series_asset_batch import (
    _record,
    _seed_full,
    _seed_transcript_only,
    _selects,
)


class _NoWorkspaceBatch:
    """隐藏工作区级批量读取能力，让签名构建退回逐系列读取。"""

    def __init__(self, workspace) -> None:
        self._workspace = workspace

    def __getattr__(self, name):
        if name == "get_video_assets_by_series":
            raise AttributeError(name)
        return getattr(self._workspace, name)


def _two_series(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    second_series = control.create_series(
        workspace_id=workspace.workspace_id, title="Second series", position=1,
    )
    second_video = control.create_video(series_id=second_series, title="Second video", source_kind="local")
    bare_video = control.create_video(series_id=series_id, title="Bare video", source_kind="local")
    _seed_full(mysql_sessions, video_id=video_id)
    _seed_transcript_only(mysql_sessions, video_id=second_video)
    return workspace, series_id, second_series, bare_video


def test_workspace_asset_batch_matches_per_series_reads(stored_video, mysql_sessions):
    workspace, series_id, second_series, _bare_video = _two_series(stored_video, mysql_sessions)

    batch = workspace.get_video_assets_by_series([series_id, second_series])

    assert set(batch) == {series_id, second_series}
    assert batch[series_id] == workspace.get_series_video_assets(series_id)
    assert batch[second_series] == workspace.get_series_video_assets(second_series)


def test_workspace_asset_batch_reads_a_constant_number_of_queries(stored_video, mysql_sessions):
    workspace, series_id, second_series, _bare_video = _two_series(stored_video, mysql_sessions)

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        workspace.get_video_assets_by_series([series_id, second_series])
    finally:
        stop()

    # 两个系列的制品也只读固定 6 条 SELECT（与单系列读取相同）。
    assert len(_selects(statements)) == 6

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        assert workspace.get_video_assets_by_series([]) == {}
    finally:
        stop()
    assert _selects(statements) == []


def test_workspace_asset_batch_can_scope_to_selected_videos(stored_video, mysql_sessions):
    workspace, series_id, _second_series, _bare_video = _two_series(stored_video, mysql_sessions)
    video_id = stored_video[2]
    full = workspace.get_series_video_assets(series_id)
    assert set(full) - {video_id}

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        scoped = workspace.get_video_assets_by_series([series_id], video_ids=[video_id])
    finally:
        stop()

    # 只返回被选中的视频，字段与整系列读取逐字段一致，查询数仍固定 6 条。
    assert set(scoped[series_id]) == {video_id}
    assert scoped[series_id][video_id] == full[video_id]
    assert len(_selects(statements)) == 6

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        assert workspace.get_video_assets_by_series([series_id], video_ids=[]) == {series_id: {}}
    finally:
        stop()
    assert _selects(statements) == []


def test_series_signatures_use_the_workspace_batch_reader(stored_video, mysql_sessions):
    workspace, series_id, second_series, _bare_video = _two_series(stored_video, mysql_sessions)

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        signatures = _build_series_signatures(workspace)
    finally:
        stop()

    # list_series 1 条 + 工作区批量 6 条，与系列数量无关。
    assert len(_selects(statements)) == 7
    assert set(signatures) == {series_id, second_series}
    assert signatures[series_id] and signatures[second_series]

    reference = _build_series_signatures(_NoWorkspaceBatch(workspace))
    assert signatures == reference


def test_full_rebuild_uses_the_workspace_batch_reader(stored_video, mysql_sessions):
    workspace, _series_id, _second_series, _bare_video = _two_series(stored_video, mysql_sessions)

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        signatures, documents = _build_signatures_and_documents(workspace)
    finally:
        stop()

    # list_series 1 条 + 工作区批量 6 条：签名与文档共享同一批制品读取。
    assert len(_selects(statements)) == 7
    reference_signatures, reference_documents = _build_signatures_and_documents(_NoWorkspaceBatch(workspace))
    assert signatures == reference_signatures
    assert documents == reference_documents
    assert documents

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        workspace_documents = _build_documents(workspace)
    finally:
        stop()

    assert len(_selects(statements)) == 7
    assert workspace_documents == _build_documents(_NoWorkspaceBatch(workspace))
    assert workspace_documents == documents

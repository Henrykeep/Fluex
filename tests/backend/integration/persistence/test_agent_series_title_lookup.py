"""agent 系列按标题查找时只读取目标行，且保持原有的精确匹配语义。"""

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository
from backend.video_summary.library.linked_models import LinkedSeries


def _save_linked(workspace, title: str, *, is_agent_managed: bool) -> str:
    return workspace.save_linked_series(
        LinkedSeries(
            series_id=new_ulid(),
            title=title,
            cover_url="",
            source_url="",
            is_agent_managed=is_agent_managed,
            videos=[],
        )
    ).series_id


def test_agent_series_lookup_is_exact_and_ignores_user_series(stored_video, mysql_sessions):
    workspace, _, _ = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    _save_linked(workspace, "Agent 课程", is_agent_managed=False)
    control.create_series(workspace_id=workspace.workspace_id, title="Agent 课程", position=99)
    agent_id = _save_linked(workspace, "Agent 课程", is_agent_managed=True)
    other_id = _save_linked(workspace, "其他课程", is_agent_managed=True)

    assert workspace.find_agent_series_id_by_title("Agent 课程") == agent_id
    assert workspace.find_agent_series_id_by_title("agent 课程") is None
    assert workspace.find_agent_series_id_by_title("其他课程") == other_id
    assert workspace.find_agent_series_id_by_title("missing") is None


def test_agent_series_lookup_returns_the_first_matching_series_by_position(stored_video):
    workspace, _, _ = stored_video
    first_id = _save_linked(workspace, "重复标题", is_agent_managed=True)
    second_id = _save_linked(workspace, "重复标题", is_agent_managed=True)

    assert first_id != second_id
    assert workspace.find_agent_series_id_by_title("重复标题") == first_id

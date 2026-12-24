from __future__ import annotations

from backend.agent.memory.context import AgentContext, ToolAvailability
from backend.agent.ports import AgentContextLoader
from backend.video_summary.library.ports import VideoLibraryReader


class WorkspaceAgentContextLoader:
    def __init__(self, workspace: VideoLibraryReader) -> None:
        self._workspace = workspace

    def load(self, session_id: str) -> AgentContext:
        scope_type, series_id, video_id = _parse_session_id(session_id)

        if scope_type == "series" or not video_id:
            workspace_view = self._workspace.get_workspace()
            series_title = self._workspace.get_series_title(series_id)
            if series_title is None:
                raise RuntimeError("当前缺少有效的 series 上下文，无法建立 Agent 会话。")
            return AgentContext(
                session_id=session_id,
                workspace_title=workspace_view.title,
                scope_type="series",
                series_id=series_id,
                series_title=series_title,
            )

        # SQL 实现把工作区/系列/视频标题、章节标题与工具探针合并为一条查询；
        # 测试替身没有该能力时退回逐项读取。
        combined_reader = getattr(self._workspace, "get_agent_video_context", None)
        if combined_reader is not None:
            combined = combined_reader(series_id, video_id)
            if combined is None:
                raise RuntimeError("当前缺少有效的 series 上下文，无法建立 Agent 会话。")
            tools = combined.tools
            return AgentContext(
                session_id=session_id,
                workspace_title=combined.workspace_title,
                scope_type="video",
                series_id=series_id,
                series_title=combined.series_title,
                video_id=video_id,
                video_title=video_id if combined.video_title is None else combined.video_title,
                overview=_map_tool_availability(None if tools is None else tools.overview),
                mindmap=_map_tool_availability(None if tools is None else tools.mindmap),
                knowledge_cards=_map_tool_availability(None if tools is None else tools.knowledge_cards),
                notes=_map_tool_availability(None if tools is None else tools.notes),
                preview=_map_tool_availability(None if tools is None else tools.preview),
                chapter_titles=combined.chapter_titles,
            )

        workspace_view = self._workspace.get_workspace()
        series_title = self._workspace.get_series_title(series_id)
        if series_title is None:
            raise RuntimeError("当前缺少有效的 series 上下文，无法建立 Agent 会话。")
        # Context inspection needs metadata, not a materialized playback file.
        tools = self._workspace.get_video_workspace_tools(series_id, video_id)
        chapter_titles = self._workspace.get_video_chapter_titles(series_id, video_id)
        video_title = self._workspace.get_video_title(series_id, video_id)
        return AgentContext(
            session_id=session_id,
            workspace_title=workspace_view.title,
            scope_type="video",
            series_id=series_id,
            series_title=series_title,
            video_id=video_id,
            video_title=video_id if video_title is None else video_title,
            overview=_map_tool_availability(None if tools is None else tools.overview),
            mindmap=_map_tool_availability(None if tools is None else tools.mindmap),
            knowledge_cards=_map_tool_availability(None if tools is None else tools.knowledge_cards),
            notes=_map_tool_availability(None if tools is None else tools.notes),
            preview=_map_tool_availability(None if tools is None else tools.preview),
            chapter_titles=chapter_titles,
        )


def _map_tool_availability(tool) -> ToolAvailability:
    if tool is None:
        return ToolAvailability()
    return ToolAvailability(
        available=tool.available,
        generated=tool.generated,
        status=tool.status,
    )


def _parse_session_id(session_id: str) -> tuple[str, str | None, str | None]:
    # The frontend appends ``::timestamp`` when a user starts another chat in
    # the same video/series scope. That suffix names a conversation instance,
    # not a workspace resource.
    scope_key = session_id.split("::", 1)[0]
    parts = [part for part in scope_key.split("|") if part]
    if not parts:
        return "series", None, None

    scope_type = parts[0]
    if scope_type == "series":
        return "series", parts[1] if len(parts) > 1 else None, None
    if scope_type == "video":
        return "video", parts[1] if len(parts) > 1 else None, parts[2] if len(parts) > 2 else None
    return "series", None, None

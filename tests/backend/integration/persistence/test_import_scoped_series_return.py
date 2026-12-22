"""导入完成后只回读目标系列，不再扫描整个工作区。"""


def _forbid_workspace_scan(workspace) -> None:
    def fail():
        raise AssertionError("import must not scan every series in the workspace")

    workspace.list_series = fail


def test_import_local_series_from_paths_reads_back_only_the_new_series(stored_video, tmp_path):
    workspace, _, _ = stored_video
    source = tmp_path / "fresh.mp4"
    source.write_bytes(b"fresh media")
    _forbid_workspace_scan(workspace)

    series = workspace.import_local_series_from_paths(title="Fresh", source_paths=[source])

    assert series.title == "Fresh"
    assert [video.title for video in series.videos] == ["fresh"]


def test_import_local_series_videos_from_paths_reads_back_only_the_target_series(stored_video, tmp_path):
    workspace, series_id, _ = stored_video
    source = tmp_path / "extra.mp4"
    source.write_bytes(b"extra media")
    _forbid_workspace_scan(workspace)

    videos = workspace.import_local_series_videos_from_paths(series_id=series_id, source_paths=[source])

    assert {video.title for video in videos} == {"Video", "extra"}

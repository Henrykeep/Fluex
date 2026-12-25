"""保存链接系列时一次取回已有视频，而不是每个视频一次查询。"""

from sqlalchemy import event, text

from backend.core.ids import new_ulid
from backend.video_summary.library.linked_models import LinkedSeries, LinkedVideo


def _linked_series(source_url, titles):
    return LinkedSeries(series_id=new_ulid(), title="Linked", cover_url="", source_url=source_url,
        videos=[LinkedVideo(source_id=f"BV{index}", item_index=1, title=title, cover_url="",
            duration_seconds=60, source_url=f"https://example/v{index}")
            for index, title in enumerate(titles, start=1)])


def test_linked_series_save_reads_existing_videos_in_one_query(stored_video, mysql_sessions):
    workspace, _, _ = stored_video
    source_url = f"https://example/series-{new_ulid()}"
    first = workspace.save_linked_series(_linked_series(source_url, [f"Episode {index}" for index in range(1, 7)]))
    statements = []
    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)
    engine = mysql_sessions.kw["bind"]
    event.listen(engine, "before_cursor_execute", record)
    try:
        second = workspace.save_linked_series(_linked_series(source_url, [f"Renamed {index}" for index in range(1, 7)]))
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert second.series_id == first.series_id
    lookups = [item for item in statements if "external_source_id" in item]
    assert len(lookups) == 1
    with mysql_sessions() as session:
        titles = session.execute(text("""SELECT v.title FROM videos v JOIN series s ON s.id=v.series_id
            WHERE s.external_source_url=:url"""), {"url": source_url}).scalars().all()
    assert sorted(titles) == [f"Renamed {index}" for index in range(1, 7)]

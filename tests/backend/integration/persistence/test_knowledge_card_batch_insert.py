"""知识卡整批一次 executemany 写入，而不是每张卡一次数据库往返。"""

import json

from sqlalchemy import event, text

from backend.video_summary.library.models import KnowledgeCardDTO


def test_save_video_knowledge_cards_writes_one_batch(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    cards = [
        KnowledgeCardDTO(f"card-{index}", f"Card {index}", "concept", f"Summary {index}",
            f"Details {index}", [f"tag-{index}"], [f"keyword-{index}"], [])
        for index in range(6)
    ]
    # 首张卡覆盖 JSON 字段与非空关联：引用另一张卡与一个不存在的卡片。
    cards[0] = KnowledgeCardDTO("card-0", "Card 0", "concept", "Summary 0", "Details 0",
        ["tag-a", "tag-b"], ["keyword-a"], ["card-3", "missing-card"])
    engine = mysql_sessions.kw["bind"]
    statements = []
    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)
    event.listen(engine, "before_cursor_execute", record)
    try:
        workspace.save_video_knowledge_cards(series_id, video_id, title="Cards", cards=cards)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    card_inserts = [item for item in statements if item.startswith("INSERT INTO knowledge_cards (")]
    assert len(card_inserts) == 1
    with mysql_sessions() as session:
        rows = session.execute(text("""SELECT id,ordinal,title,tags,keywords,related_card_ids FROM knowledge_cards
            WHERE video_id=:video ORDER BY ordinal"""), {"video": video_id}).mappings().all()
    assert [row["title"] for row in rows] == [f"Card {index}" for index in range(6)]
    assert [row["ordinal"] for row in rows] == list(range(6))
    stored_ids = [row["id"] for row in rows]
    tags = json.loads(rows[0]["tags"]) if isinstance(rows[0]["tags"], str) else rows[0]["tags"]
    keywords = json.loads(rows[0]["keywords"]) if isinstance(rows[0]["keywords"], str) else rows[0]["keywords"]
    related = json.loads(rows[0]["related_card_ids"]) if isinstance(rows[0]["related_card_ids"], str) else rows[0]["related_card_ids"]
    assert tags == ["tag-a", "tag-b"]
    assert keywords == ["keyword-a"]
    assert related == [stored_ids[3]]

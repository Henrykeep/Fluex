"""对话排队轮询的语句预算：等待中的轮询不在同一快照上重复读写。"""

from sqlalchemy import event, text

from backend.core.chat_queue import SqlChatQueue
from backend.core.context import WorkspaceContext
from backend.core.ids import new_ulid


def _record(mysql_sessions):
    engine = mysql_sessions.kw["bind"]
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(" ".join(statement.split()))

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _cleanup(mysql_sessions, *actors):
    with mysql_sessions.begin() as session:
        for actor in actors:
            session.execute(text("DELETE FROM chat_requests WHERE actor_id=:actor"), {"actor": actor})


def _reads(statements):
    return [item for item in statements if item.startswith("SELECT") and "FROM chat_requests" in item]


def _assert_single_admission_snapshot(reads):
    assert len(reads) == 1
    # 自身状态、容量计数与队首候选都来自这一条 SELECT。
    assert "SELECT status FROM chat_requests WHERE id=" in reads[0]
    assert "COUNT(*) FROM chat_requests WHERE status IN ('running','cancelling')" in reads[0]
    assert "FROM chat_requests AS queued" in reads[0]


def test_admission_poll_reads_state_capacity_and_queue_head_in_one_statement(mysql_sessions):
    queue = SqlChatQueue(mysql_sessions, capacity=1)
    holder = WorkspaceContext(new_ulid(), new_ulid(), new_ulid())
    waiter = WorkspaceContext(new_ulid(), new_ulid(), new_ulid())
    running, waiting = new_ulid(), new_ulid()
    statements, stop = _record(mysql_sessions)
    try:
        queue.enqueue(holder, running)
        assert queue.try_start(holder, running)
        queue.enqueue(waiter, waiting)
        statements.clear()
        assert queue.try_start(waiter, waiting) is False
    finally:
        stop()
        _cleanup(mysql_sessions, holder.actor_id, waiter.actor_id)

    assert len(statements) == 3
    assert not any("FOR UPDATE" in item for item in statements)
    _assert_single_admission_snapshot(_reads(statements))


def test_admission_promotes_from_the_same_snapshot(mysql_sessions):
    queue = SqlChatQueue(mysql_sessions, capacity=1)
    context = WorkspaceContext(new_ulid(), new_ulid(), new_ulid())
    operation = new_ulid()
    statements, stop = _record(mysql_sessions)
    try:
        queue.enqueue(context, operation)
        statements.clear()
        assert queue.try_start(context, operation) is True
    finally:
        stop()
        _cleanup(mysql_sessions, context.actor_id)

    assert len(statements) == 4
    assert not any("FOR UPDATE" in item for item in statements)
    _assert_single_admission_snapshot(_reads(statements))


def test_enqueue_counts_global_and_actor_waiting_in_one_statement(mysql_sessions):
    queue = SqlChatQueue(mysql_sessions)
    context = WorkspaceContext(new_ulid(), new_ulid(), new_ulid())
    statements, stop = _record(mysql_sessions)
    try:
        queue.enqueue(context, new_ulid())
    finally:
        stop()
        _cleanup(mysql_sessions, context.actor_id)

    assert len(statements) == 4
    reads = _reads(statements)
    assert len(reads) == 1
    assert reads[0].count("COUNT(*)") == 2

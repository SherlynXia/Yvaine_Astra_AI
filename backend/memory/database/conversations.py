"""对话历史"""
from ._core import get_conn, _now

def append_conversation(session_id: str, user_id: str, role: str, content: str,
                        room_id: str = "", is_addressed_to_ai: int = 0,
                        utterance_type: str = "") -> int:

    import traceback
    _frame = traceback.extract_stack()[-2]
    print(
        f"[DB] 📝 append_conversation | role={role} | content={content[:20]!r} "
        f"| caller={_frame.filename.split('/')[-1]}:{_frame.lineno} ({_frame.name})",
        flush=True,
    )
    
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO conversation_history "
        "(session_id, user_id, role, content, room_id, is_addressed_to_ai, utterance_type, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (session_id, user_id, role, content, room_id or session_id,
         is_addressed_to_ai, utterance_type, _now()),
    )
    conn.commit()
    return cur.lastrowid

def load_conversation(session_id: str, user_id: str, limit: int = 20) -> list[dict]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT role, content, created_at FROM conversation_history "
        "WHERE session_id = ? AND user_id = ? ORDER BY id DESC LIMIT ?",
        (session_id, user_id, limit),
    ).fetchall()
    return [
        {"role": r["role"], "content": r["content"], "created_at": r["created_at"]}
        for r in reversed(rows)
    ]

def load_conversation_by_user(user_id: str, limit: int = 20) -> list[dict]:
    """按 user_id 查最近的对话（跨 session_id），用于 ConversationStore 跨连接持久。
    只加载 is_addressed_to_ai=1 的（和 AI 相关的对话，不含 to_user 的）。
    返回按时间正序（旧→新）。"""
    conn = get_conn()
    rows = conn.execute(
        "SELECT role, content, created_at FROM conversation_history "
        "WHERE user_id = ? AND is_addressed_to_ai = 1 "
        "ORDER BY id DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()
    return [
        {"role": r["role"], "content": r["content"], "created_at": r["created_at"]}
        for r in reversed(rows)
    ]

def load_recent_conversations(session_id: str = "", room_id: str = "", days: int = 3, limit: int = 40) -> list[dict]:
    """按 session_id 或 room_id 查近期对话。room_id 优先。"""
    from datetime import timedelta
    cutoff = (datetime.now() - timedelta(days=days)).isoformat()
    conn = get_conn()
    if room_id:
        rows = conn.execute(
            "SELECT c.user_id, c.role, c.content, c.created_at, u.name AS user_name "
            "FROM conversation_history c LEFT JOIN users u ON c.user_id = u.user_id "
            "WHERE c.room_id = ? AND c.created_at > ? ORDER BY c.id DESC LIMIT ?",
            (room_id, cutoff, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT c.user_id, c.role, c.content, c.created_at, u.name AS user_name "
            "FROM conversation_history c LEFT JOIN users u ON c.user_id = u.user_id "
            "WHERE c.session_id = ? AND c.created_at > ? ORDER BY c.id DESC LIMIT ?",
            (session_id, cutoff, limit),
        ).fetchall()
    return [dict(r) for r in reversed(rows)]

def purge_old_conversations(days: int = 3) -> int:
    from datetime import timedelta
    cutoff = (datetime.now() - timedelta(days=days)).isoformat()
    conn = get_conn()
    n = conn.execute("DELETE FROM conversation_history WHERE created_at < ?", (cutoff,)).rowcount
    conn.commit()
    return n

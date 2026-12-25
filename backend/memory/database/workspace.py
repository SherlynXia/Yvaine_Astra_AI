"""工作记忆（话题 + 素材）"""
import uuid
from datetime import datetime
from ._core import get_conn, _now

def insert_workspace_topic(
    user_id: str,
    title: str,
    summary: str = "",
    subject_ids: list[str] | None = None,
    ttl_days: int = 7,
) -> str:
    import json
    conn = get_conn()
    tid = str(uuid.uuid4())
    now = _now()
    conn.execute(
        "INSERT INTO workspace_topics "
        "(topic_id, user_id, subject_ids, title, summary, status, ttl_days, created_at, last_touched_at, item_count) "
        "VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, 0)",
        (tid, user_id, json.dumps(subject_ids or [user_id], ensure_ascii=False),
         title, summary, ttl_days, now, now),
    )
    conn.commit()
    return tid

def get_workspace_topic(topic_id: str) -> dict | None:
    conn = get_conn()
    row = conn.execute("SELECT * FROM workspace_topics WHERE topic_id = ?", (topic_id,)).fetchone()
    return dict(row) if row else None

def list_active_topics(user_id: str, limit: int = 10) -> list[dict]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM workspace_topics WHERE user_id = ? AND status = 'active' "
        "ORDER BY last_touched_at DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]

def touch_workspace_topic(topic_id: str):
    conn = get_conn()
    conn.execute(
        "UPDATE workspace_topics SET last_touched_at = ?, item_count = item_count + 1 WHERE topic_id = ?",
        (_now(), topic_id),
    )
    conn.commit()

def update_topic_summary(topic_id: str, summary: str):
    conn = get_conn()
    conn.execute(
        "UPDATE workspace_topics SET summary = ?, last_touched_at = ? WHERE topic_id = ?",
        (summary, _now(), topic_id),
    )
    conn.commit()

def archive_workspace_topic(topic_id: str):
    conn = get_conn()
    conn.execute(
        "UPDATE workspace_topics SET status = 'archived' WHERE topic_id = ?",
        (topic_id,),
    )
    conn.commit()

def reactivate_workspace_topic(topic_id: str):
    conn = get_conn()
    conn.execute(
        "UPDATE workspace_topics SET status = 'active', last_touched_at = ? WHERE topic_id = ?",
        (_now(), topic_id),
    )
    conn.commit()

def list_stale_topics(now: str | None = None) -> list[dict]:
    """列出应归档的话题：last_touched_at + ttl_days < now"""
    from datetime import timedelta
    if now is None:
        now = _now()
    conn = get_conn()
    rows = conn.execute("SELECT * FROM workspace_topics WHERE status = 'active'").fetchall()
    stale = []
    now_dt = datetime.fromisoformat(now)
    for r in rows:
        try:
            last = datetime.fromisoformat(r["last_touched_at"])
        except Exception:
            continue
        if now_dt > last + timedelta(days=r["ttl_days"]):
            stale.append(dict(r))
    return stale

def insert_workspace_item(topic_id: str, content: str, item_type: str = "setting") -> str:
    conn = get_conn()
    iid = str(uuid.uuid4())
    now = _now()
    conn.execute(
        "INSERT INTO workspace_items (item_id, topic_id, item_type, content, created_at, last_touched_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (iid, topic_id, item_type, content, now, now),
    )
    conn.execute(
        "UPDATE workspace_topics SET last_touched_at = ?, item_count = item_count + 1 WHERE topic_id = ?",
        (now, topic_id),
    )
    conn.commit()
    return iid

def get_workspace_item(item_id: str) -> dict | None:
    conn = get_conn()
    row = conn.execute("SELECT * FROM workspace_items WHERE item_id = ?", (item_id,)).fetchone()
    return dict(row) if row else None

def list_workspace_items(topic_id: str, limit: int = 50) -> list[dict]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM workspace_items WHERE topic_id = ? ORDER BY created_at ASC LIMIT ?",
        (topic_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]

def touch_workspace_item(item_id: str):
    conn = get_conn()
    conn.execute(
        "UPDATE workspace_items SET last_touched_at = ? WHERE item_id = ?",
        (_now(), item_id),
    )
    conn.commit()

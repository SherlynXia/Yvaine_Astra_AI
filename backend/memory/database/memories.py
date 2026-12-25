"""用户记忆 + AI 反思 + AI 行为"""
import uuid
from datetime import date, datetime
from ._core import get_conn, _now

def insert_user_memory(
    user_id: str,
    mem_type: str,
    content: str,
    importance: float = 0.5,
    subject_id: str | None = None,
    scope: str = "private",
    source_id: str | None = None,
    expires_at: str | None = None,
    status: str = "consolidated",
    advance_minutes: int | None = None,
    is_reminder: int = 0,
) -> str:
    conn = get_conn()
    mid = str(uuid.uuid4())
    now = _now()
    conn.execute(
        """INSERT INTO user_memories
           (memory_id, user_id, subject_id, type, content, scope, source_id,
            importance, created_at, last_accessed, access_count, decay_applied_at,
            expires_at, status, advance_minutes, is_reminder)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)""",
        (mid, user_id, subject_id or user_id, mem_type, content, scope,
         source_id or user_id, importance, now, now, now, expires_at, status,
         advance_minutes if advance_minutes is not None else 0,
         is_reminder),
    )
    conn.commit()
    return mid

def get_user_memory(memory_id: str) -> dict | None:
    conn = get_conn()
    row = conn.execute("SELECT * FROM user_memories WHERE memory_id = ?", (memory_id,)).fetchone()
    return dict(row) if row else None

def touch_user_memory(memory_id: str):
    conn = get_conn()
    conn.execute(
        "UPDATE user_memories SET last_accessed = ?, access_count = access_count + 1 WHERE memory_id = ?",
        (_now(), memory_id),
    )
    conn.commit()

def list_user_memories(user_id: str, limit: int = 100) -> list[dict]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM user_memories WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]

def get_core_memories(user_id: str, limit: int = 5) -> list[dict]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT memory_id, content, importance, scope, subject_id, created_at FROM user_memories "
        "WHERE user_id = ? AND type = 'fact' AND importance >= 0.6 "
        "AND status = 'consolidated' "
        "ORDER BY importance DESC, created_at DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]

def reinforce_user_memory(memory_id: str, delta: float, reset_decay: bool = True) -> tuple[float, float]:
    conn = get_conn()
    row = conn.execute("SELECT importance FROM user_memories WHERE memory_id = ?", (memory_id,)).fetchone()
    if not row:
        return 0.0, 0.0
    old_imp = row["importance"]
    new_imp = max(0.1, min(0.95, round(old_imp + delta, 3)))
    now = _now()
    if reset_decay:
        conn.execute(
            "UPDATE user_memories SET importance = ?, last_accessed = ?, decay_applied_at = ? WHERE memory_id = ?",
            (new_imp, now, now, memory_id),
        )
    else:
        conn.execute(
            "UPDATE user_memories SET importance = ?, last_accessed = ? WHERE memory_id = ?",
            (new_imp, now, memory_id),
        )
    conn.commit()
    return old_imp, new_imp

def purge_expired_memories() -> list[str]:
    """删除已过期 1 小时以上的事件记忆（给 reminder_loop 留 1 小时推送窗口）"""
    from datetime import timedelta
    conn = get_conn()
    cutoff = (datetime.now() - timedelta(hours=1)).isoformat()
    rows = conn.execute(
        "SELECT memory_id FROM user_memories WHERE expires_at IS NOT NULL AND expires_at < ?",
        (cutoff,),
    ).fetchall()
    if not rows:
        return []
    ids = [r["memory_id"] for r in rows]
    placeholders = ",".join("?" * len(ids))
    conn.execute(f"DELETE FROM user_memories WHERE memory_id IN ({placeholders})", ids)
    conn.commit()
    return ids   # 返回 id 列表，供上层同步删 Chroma

def update_memory_content(memory_id: str, content: str):
    """融合/追加时更新记忆正文"""
    conn = get_conn()
    conn.execute(
        "UPDATE user_memories SET content = ?, last_accessed = ? WHERE memory_id = ?",
        (content, _now(), memory_id),
    )
    conn.commit()

def mark_superseded(memory_id: str, new_id: str, reason: str = "update") -> None:
    conn = get_conn()
    conn.execute(
        "UPDATE user_memories SET superseded_by = ?, supersede_reason = ?, "
        "status = 'superseded', pending_new_id = NULL, "
        "importance = MAX(0.1, importance * 0.5) WHERE memory_id = ?",
        (new_id, reason, memory_id),
    )
    conn.commit()

def mark_pending_consolidate(memory_id: str, new_id: str) -> None:
    """在线写入发现相近旧记忆时，标旧记忆 pending，等后台融合"""
    conn = get_conn()
    conn.execute(
        "UPDATE user_memories SET status = 'pending_consolidate', pending_new_id = ? "
        "WHERE memory_id = ?",
        (new_id, memory_id),
    )
    conn.commit()

def set_status(memory_id: str, status: str) -> None:
    """通用状态变更（后台融合失败时恢复 consolidated）"""
    conn = get_conn()
    conn.execute(
        "UPDATE user_memories SET status = ?, pending_new_id = NULL WHERE memory_id = ?",
        (status, memory_id),
    )
    conn.commit()

def list_pending_consolidate() -> list[dict]:
    """后台融合任务：拿所有 pending_consolidate 的旧记忆"""
    conn = get_conn()
    rows = conn.execute(
        "SELECT memory_id, user_id, subject_id, type, content, importance, pending_new_id "
        "FROM user_memories WHERE status = 'pending_consolidate' AND pending_new_id IS NOT NULL"
    ).fetchall()
    return [dict(r) for r in rows]

def list_active_user_memories(user_id: str, limit: int = 100) -> list[dict]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM user_memories WHERE user_id = ? AND superseded_by IS NULL "
        "ORDER BY created_at DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]

def insert_reflection(user_id: str, content: str, importance: float = 0.8, evidence_ids: str = "") -> str:
    conn = get_conn()
    rid = str(uuid.uuid4())
    now = _now()
    conn.execute(
        "INSERT INTO ai_reflections (reflection_id, user_id, content, importance, evidence_ids, created_at, last_accessed, access_count) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
        (rid, user_id, content, importance, evidence_ids, now, now),
    )
    conn.commit()
    return rid

def list_reflections(user_id: str, limit: int = 20) -> list[dict]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM ai_reflections WHERE user_id = ? ORDER BY importance DESC, created_at DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]

def decay_reflection(reflection_id: str, delta: float = 0.15) -> tuple[float, float]:
    """降低反思 importance（用于新旧反思冲突时衰减旧反思）"""
    conn = get_conn()
    row = conn.execute(
        "SELECT importance FROM ai_reflections WHERE reflection_id = ?", (reflection_id,)
    ).fetchone()
    if not row:
        return 0.0, 0.0
    old_imp = row["importance"]
    new_imp = max(0.0, round(old_imp - delta, 3))
    conn.execute(
        "UPDATE ai_reflections SET importance = ?, last_accessed = ? WHERE reflection_id = ?",
        (new_imp, _now(), reflection_id),
    )
    conn.commit()
    return old_imp, new_imp

def reinforce_reflection(reflection_id: str, delta: float = 0.05) -> tuple[float, float]:
    """提升反思 importance（用于相近反思的重复强化）"""
    conn = get_conn()
    row = conn.execute(
        "SELECT importance FROM ai_reflections WHERE reflection_id = ?", (reflection_id,)
    ).fetchone()
    if not row:
        return 0.0, 0.0
    old_imp = row["importance"]
    new_imp = min(1.0, round(old_imp + delta, 3))
    conn.execute(
        "UPDATE ai_reflections SET importance = ?, last_accessed = ?, access_count = access_count + 1 WHERE reflection_id = ?",
        (new_imp, _now(), reflection_id),
    )
    conn.commit()
    return old_imp, new_imp

def update_reflection_content(reflection_id: str, content: str, evidence_ids: str = "") -> None:
    conn = get_conn()
    conn.execute(
        "UPDATE ai_reflections SET content = ?, evidence_ids = ?, "
        "last_accessed = ?, access_count = access_count + 1 "
        "WHERE reflection_id = ?",
        (content, evidence_ids, _now(), reflection_id),
    )
    conn.commit()

def insert_behavior(user_id: str, content: str, importance: float = 0.7,
                    source: str = "user_feedback", triggered_by: str = "ai_self") -> str:
    conn = get_conn()
    bid = str(uuid.uuid4())
    now = _now()
    conn.execute(
        "INSERT INTO ai_behaviors "
        "(behavior_id, user_id, content, importance, source, triggered_by, created_at, last_accessed, access_count) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)",
        (bid, user_id, content, importance, source, triggered_by, now, now),
    )
    conn.commit()
    return bid

def list_behaviors(limit: int = 20) -> list[dict]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM ai_behaviors ORDER BY importance DESC, created_at DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [dict(r) for r in rows]

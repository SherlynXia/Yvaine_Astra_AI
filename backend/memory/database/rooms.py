"""房间 + 成员 + 摘要 + 提醒"""
import uuid
from datetime import datetime
from ._core import get_conn, _now

_INACTIVE_PLACEHOLDER = "1970-01-01T00:00:00"

def get_or_create_default_room() -> dict:
    conn = get_conn()
    row = conn.execute("SELECT * FROM rooms WHERE room_id = 'room_default'").fetchone()
    if row:
        return dict(row)
    now = _now()
    conn.execute(
        "INSERT INTO rooms (room_id, room_name, owner_user_id, status, created_at, last_active_at) "
        "VALUES ('room_default', '渊鸢的房间', 'ai_self', 'active', ?, ?)",
        (now, now),
    )
    conn.commit()
    return {"room_id": "room_default", "room_name": "渊鸢的房间", "owner_user_id": "ai_self", "status": "active"}

def create_room(owner_user_id: str, room_name: str) -> str:
    conn = get_conn()
    rid = str(uuid.uuid4())
    now = _now()
    conn.execute(
        "INSERT INTO rooms (room_id, room_name, owner_user_id, status, created_at, last_active_at) "
        "VALUES (?, ?, ?, 'active', ?, ?)",
        (rid, room_name, owner_user_id, now, now),
    )
    conn.commit()
    return rid

def get_room(room_id: str) -> dict | None:
    conn = get_conn()
    row = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (room_id,)).fetchone()
    return dict(row) if row else None

def list_active_rooms(limit: int = 20) -> list[dict]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM rooms WHERE status = 'active' ORDER BY last_active_at DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [dict(r) for r in rows]

def touch_room(room_id: str) -> None:
    conn = get_conn()
    conn.execute("UPDATE rooms SET last_active_at = ? WHERE room_id = ?", (_now(), room_id))
    conn.commit()

def join_room(room_id: str, user_id: str) -> bool:
    """返回 True 表示首次进入（之前不在房间）"""
    conn = get_conn()
    existing = conn.execute(
        "SELECT 1 FROM room_members WHERE room_id = ? AND user_id = ? AND status = 'active'",
        (room_id, user_id),
    ).fetchone()
    is_new = existing is None
    now = _now()
    # 首次 INSERT 用极老时间戳占位：满足 NOT NULL 约束，但 list_active_members 不认它
    # 用户发言后 touch_member 才写真实 last_seen_at
    conn.execute(
        "INSERT INTO room_members (room_id, user_id, joined_at, last_seen_at, status) "
        "VALUES (?, ?, ?, ?, 'active') "
        "ON CONFLICT(room_id, user_id) DO UPDATE SET status = 'active'",
        (room_id, user_id, now, _INACTIVE_PLACEHOLDER),
    )
    conn.commit()
    touch_room(room_id)
    return is_new

def leave_room(room_id: str, user_id: str) -> None:
    conn = get_conn()
    conn.execute(
        "UPDATE room_members SET status = 'left', last_seen_at = ? "
        "WHERE room_id = ? AND user_id = ?",
        (_now(), room_id, user_id),
    )
    conn.commit()

def touch_member(room_id: str, user_id: str) -> None:
    conn = get_conn()
    now = _now()
    conn.execute(
        "UPDATE room_members SET last_seen_at = ? WHERE room_id = ? AND user_id = ?",
        (now, room_id, user_id),
    )
    conn.commit()
    touch_room(room_id)

def list_active_members(room_id: str, active_minutes: int = 30) -> list[dict]:
    """最近 active_minutes 分钟内有活动、且未离开的成员"""
    from datetime import timedelta
    cutoff = (datetime.now() - timedelta(minutes=active_minutes)).isoformat()
    conn = get_conn()
    rows = conn.execute(
        "SELECT m.user_id, m.last_seen_at, u.name AS user_name "
        "FROM room_members m LEFT JOIN users u ON m.user_id = u.user_id "
        "WHERE m.room_id = ? AND m.status = 'active' AND m.last_seen_at > ? "
        "ORDER BY m.last_seen_at DESC",
        (room_id, cutoff),
    ).fetchall()
    return [dict(r) for r in rows]

def get_user_current_room(user_id: str) -> str | None:
    """用户当前所在房间（最近一次活跃的 active 房间）"""
    conn = get_conn()
    row = conn.execute(
        "SELECT room_id FROM room_members "
        "WHERE user_id = ? AND status = 'active' "
        "ORDER BY last_seen_at DESC LIMIT 1",
        (user_id,),
    ).fetchone()
    return row["room_id"] if row else None

def load_room_context(room_id: str, days: int = 3, limit: int = 40) -> dict:
    """返回 {summaries: [...], messages: [...]}，messages 只含未压缩部分"""
    from datetime import timedelta
    cutoff = (datetime.now() - timedelta(days=days)).isoformat()
    conn = get_conn()

    # 1. 该房间所有 summary
    summaries = conn.execute(
        "SELECT start_id, end_id, summary, created_at FROM conversation_summaries "
        "WHERE room_id = ? AND (expires_at IS NULL OR expires_at > ?) "
        "ORDER BY end_id ASC",
        (room_id, _now()),
    ).fetchall()

    # 2. 未压缩的原始对话（id > 最大 end_id）
    max_end = summaries[-1]["end_id"] if summaries else 0
    rows = conn.execute(
        "SELECT c.id, c.user_id, c.role, c.content, c.created_at, u.name AS user_name "
        "FROM conversation_history c LEFT JOIN users u ON c.user_id = u.user_id "
        "WHERE c.room_id = ? AND c.id > ? AND c.created_at > ? "
        "ORDER BY c.id ASC LIMIT ?",
        (room_id, max_end, cutoff, limit),
    ).fetchall()

    return {
        "summaries": [dict(s) for s in summaries],
        "messages": [dict(r) for r in rows],
    }

def list_pending_respond(room_id: str, minutes: int = 30, limit: int = 3) -> list[dict]:
    """最近 should_ai_respond=1 且未回应的消息（保持原样，不动）"""
    from datetime import timedelta
    cutoff = (datetime.now() - timedelta(minutes=minutes)).isoformat()
    conn = get_conn()
    rows = conn.execute(
        "SELECT c.id, c.user_id, c.role, c.content, c.created_at, u.name AS user_name "
        "FROM conversation_history c LEFT JOIN users u ON c.user_id = u.user_id "
        "WHERE c.room_id = ? AND c.should_ai_respond = 1 "
        "AND (c.ai_responded IS NULL OR c.ai_responded = 0) "
        "AND c.created_at > ? ORDER BY c.id DESC LIMIT ?",
        (room_id, cutoff, limit),
    ).fetchall()
    return [dict(r) for r in reversed(rows)]

def get_conversation(conv_id: int) -> dict | None:
    """按 id 取单条 conversation_history（含 user_name join）"""
    conn = get_conn()
    row = conn.execute(
        "SELECT c.id, c.session_id, c.user_id, c.role, c.content, "
        "c.room_id, c.is_addressed_to_ai, c.utterance_type, "
        "c.should_ai_respond, c.ai_responded, c.created_at, "
        "u.name AS user_name "
        "FROM conversation_history c LEFT JOIN users u ON c.user_id = u.user_id "
        "WHERE c.id = ?",
        (conv_id,),
    ).fetchone()
    return dict(row) if row else None

def mark_conv_responded(conv_id: int) -> int:
    """单条精确标记：AI 已回应某条 pending（幂等）"""
    conn = get_conn()
    n = conn.execute(
        "UPDATE conversation_history SET ai_responded = 1 WHERE id = ? "
        "AND (ai_responded IS NULL OR ai_responded = 0)",
        (conv_id,),
    ).rowcount
    conn.commit()
    return n

def mark_pending_responded(room_id: str, conv_ids: list[int] | None = None) -> int:
    """标记 pending 已回应。
    - conv_ids 传入列表 → 精确标记这些 id（推荐）
    - conv_ids 为 None → 房间级粗标记（兼容旧调用）
    """
    conn = get_conn()
    if conv_ids:
        placeholders = ",".join("?" * len(conv_ids))
        n = conn.execute(
            f"UPDATE conversation_history SET ai_responded = 1 "
            f"WHERE id IN ({placeholders}) AND (ai_responded IS NULL OR ai_responded = 0)",
            conv_ids,
        ).rowcount
    else:
        n = conn.execute(
            "UPDATE conversation_history SET ai_responded = 1 "
            "WHERE room_id = ? AND should_ai_respond = 1 "
            "AND (ai_responded IS NULL OR ai_responded = 0)",
            (room_id,),
        ).rowcount
    conn.commit()
    return n

def list_due_reminders(now: datetime | None = None) -> list[dict]:
    """找所有到点的提醒。
    触发时间 = expires_at - advance_minutes
    事件本身过期超过 1 小时就跳过（错过太久无意义，标记为已处理避免下次再扫到）。
    """
    from datetime import timedelta
    if now is None:
        now = datetime.now()
    conn = get_conn()
    rows = conn.execute(
        "SELECT memory_id, user_id, subject_id, content, expires_at, advance_minutes "
        "FROM user_memories "
        "WHERE type = 'event' AND is_reminder = 1 AND expires_at IS NOT NULL "
        "AND proactive_reminded_at IS NULL "
        "AND status = 'consolidated' "
        "AND superseded_by IS NULL"
    ).fetchall()
    due: list[dict] = []
    for r in rows:
        try:
            exp = datetime.fromisoformat(r["expires_at"])
        except Exception:
            continue
        advance = r["advance_minutes"] or 0
        trigger_time = exp - timedelta(minutes=advance)
        if trigger_time > now:
            continue
        # 事件本身已过 1 小时以上 → 标记为已处理，不推送
        if (now - exp).total_seconds() > 3600:
            conn.execute(
                "UPDATE user_memories SET proactive_reminded_at = ? WHERE memory_id = ?",
                (_now(), r["memory_id"]),
            )
            continue
        due.append(dict(r))
    conn.commit()
    return due

def mark_reminder_sent(memory_id: str) -> None:
    """标记某条 event 已发过提醒"""
    conn = get_conn()
    conn.execute(
        "UPDATE user_memories SET proactive_reminded_at = ? WHERE memory_id = ?",
        (_now(), memory_id),
    )
    conn.commit()

def purge_expired_summaries() -> list[str]:
    """已过期 summary 不再删除——删了之后老消息会"复活"成未压缩，导致重复压缩。
    改为只返回（供日志统计），由 load_room_context 的 expires_at 过滤。
    conversation_history 3 天 purge 后，老 summary 指向的 id 不存在，注入时自然被跳过。"""
    from datetime import timedelta
    conn = get_conn()
    now = _now()
    cutoff = (datetime.now() - timedelta(days=1)).isoformat()
    rows = conn.execute(
        "SELECT summary_id FROM conversation_summaries "
        "WHERE (expires_at IS NOT NULL AND expires_at < ?) "
        "   OR (expires_at IS NULL AND created_at < ?)",
        (now, cutoff),
    ).fetchall()
    return [r["summary_id"] for r in rows]

def get_next_reminder_trigger_time() -> datetime | None:
    """找最近一条待提醒 event 的**未来**触发时间（只返回 > now 的）。
    已过点的 reminder（目标用户不在线）不参与 sleep 计算，避免 1 秒重试死循环。"""
    from datetime import timedelta
    conn = get_conn()
    now = datetime.now()
    rows = conn.execute(
        "SELECT expires_at, advance_minutes FROM user_memories "
        "WHERE type = 'event' AND is_reminder = 1 AND expires_at IS NOT NULL "
        "AND proactive_reminded_at IS NULL "
        "AND status = 'consolidated' AND superseded_by IS NULL"
    ).fetchall()
    earliest = None
    for r in rows:
        try:
            exp = datetime.fromisoformat(r["expires_at"])
        except Exception:
            continue
        adv = r["advance_minutes"] or 0
        trigger = exp - timedelta(minutes=adv)
        if trigger <= now:
            continue
        if earliest is None or trigger < earliest:
            earliest = trigger
    return earliest

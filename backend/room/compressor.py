# backend/room/compressor.py
"""房间对话压缩：30 分钟前的对话压成 summary，写 conversation_summaries"""

from datetime import datetime, timedelta

from memory import database
import asyncio

_COMPRESS_PROMPT = """把下面这段房间对话压缩成 2-3 句话，保留：
- 谁说了什么关键信息
- 有没有约定、计划、待办
- 有没有情绪明显的发言

对话：
{conversation}

摘要（直接输出摘要文本，不要 JSON、不要前缀）："""


def _select_uncompressed(room_id: str, older_than_minutes: int = 0, limit: int = 50) -> list[dict]:
    """找 room_id 下 created_at < now - older_than_minutes 且 id 不在任何 summary 范围里的消息。
    older_than_minutes=0 表示不限时间，取最早的未压缩消息。"""
    cutoff = (datetime.now() - timedelta(minutes=older_than_minutes)).isoformat()
    conn = database.get_conn()

    # 已有的 summary 覆盖范围
    summaries = conn.execute(
        "SELECT start_id, end_id FROM conversation_summaries WHERE room_id = ?",
        (room_id,),
    ).fetchall()
    covered = set()
    for s in summaries:
        for i in range(s["start_id"], s["end_id"] + 1):
            covered.add(i)

    rows = conn.execute(
        "SELECT c.id, c.user_id, c.role, c.content, c.created_at, u.name AS user_name "
        "FROM conversation_history c LEFT JOIN users u ON c.user_id = u.user_id "
        "WHERE c.room_id = ? AND c.created_at < ? "
        "ORDER BY c.id ASC LIMIT ?",
        (room_id, cutoff, limit),
    ).fetchall()

    return [dict(r) for r in rows if r["id"] not in covered]

def _count_uncompressed(room_id: str) -> int:
    """该房间当前未压缩消息总数（不限时间）"""
    conn = database.get_conn()
    summaries = conn.execute(
        "SELECT start_id, end_id FROM conversation_summaries WHERE room_id = ?",
        (room_id,),
    ).fetchall()
    if summaries:
        max_end = max(s["end_id"] for s in summaries)
        row = conn.execute(
            "SELECT COUNT(*) FROM conversation_history WHERE room_id = ? AND id > ?",
            (room_id, max_end),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT COUNT(*) FROM conversation_history WHERE room_id = ?",
            (room_id,),
        ).fetchone()
    return row[0] if row else 0

def _write_summary(room_id: str, messages: list[dict], summary_text: str) -> None:
    conn = database.get_conn()
    conn.execute(
        "INSERT INTO conversation_summaries "
        "(summary_id, room_id, start_id, end_id, summary, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            f"sum_{room_id}_{messages[0]['id']}_{messages[-1]['id']}",
            room_id,
            messages[0]["id"],
            messages[-1]["id"],
            summary_text,
            database._now(),
        ),
    )
    conn.commit()


async def compress_room(provider, room_id: str = "room_default",
                        min_messages: int = 5, max_uncompressed: int = 10,
                        stale_minutes: int = 10) -> dict:
    """
    两种触发（OR）：
      ① 未压缩总数 >= max_uncompressed（10 条）→ 不管时间，立刻压
      ② stale_minutes（10 分钟）前的未压缩 >= min_messages（5 条）→ 压这些
    """
    total_uncompressed = _count_uncompressed(room_id)
    stale_messages = _select_uncompressed(room_id, older_than_minutes=stale_minutes, limit=50)

    trigger_by_count = total_uncompressed >= max_uncompressed
    trigger_by_age = len(stale_messages) >= min_messages

    if not (trigger_by_count or trigger_by_age):
        return {"compressed": 0, "skipped": total_uncompressed}

    if trigger_by_count:
        # 超量优先：不管时间，压最早的 50 条
        messages = _select_uncompressed(room_id, older_than_minutes=0, limit=50)
        print(
            f"[Compressor] 🚨 未压缩 {total_uncompressed} 条 ≥ {max_uncompressed}，超量触发",
            flush=True,
        )
    else:
        # 时间触发：只压 10 分钟前的
        messages = stale_messages
        print(
            f"[Compressor] ⏰ {stale_minutes} 分钟前 {len(stale_messages)} 条 ≥ {min_messages}，时间触发",
            flush=True,
        )

    if len(messages) < min_messages:
        return {"compressed": 0, "skipped": len(messages)}

    # 拼对话文本
    lines = []
    for m in messages:
        speaker = m.get("user_name") or ("渊鸢" if m["role"] == "assistant" else m["user_id"][:8])
        content = (m["content"] or "").replace("\n", " ").strip()
        lines.append(f"{speaker}：{content[:200]}")
    conversation = "\n".join(lines)

    prompt = _COMPRESS_PROMPT.format(conversation=conversation)

    raw = ""
    for attempt in range(2):
        try:
            raw = await provider.chat(
                [{"role": "user", "content": prompt}],
                temperature=0.3,
                max_tokens=400,
            )
        except Exception as e:
            print(f"[Compressor] ⚠️ LLM 调用失败（第 {attempt+1} 次）: {e}", flush=True)
            raw = ""
        if raw and raw.strip() and len(raw.strip()) >= 10:
            break
        if attempt == 0:
            print(f"[Compressor] 🔄 返回空/过短，1s 后重试 | raw={raw[:50]!r}", flush=True)
            await asyncio.sleep(1.0)

    summary = (raw or "").strip()

    try:
        database.insert_llm_trace(
            task_type="compress",
            model=type(provider).__name__,
            prompt=prompt,
            response=raw or "",
            parsed_ok=1 if summary and len(summary) >= 10 else 0,
            prompt_version="v1",
            message_id="",
        )
    except Exception as e:
        print(f"[Compressor] ⚠️ trace 埋点失败: {e}", flush=True)

    if not summary or len(summary) < 10:
        print(f"[Compressor] ⚠️ 压缩结果为空（2 次），跳过 | messages={len(messages)} raw={raw[:100]!r}", flush=True)
        return {"compressed": 0, "skipped": len(messages)}

    _write_summary(room_id, messages, summary[:500])
    print(f"[Compressor] 📦 压缩 {len(messages)} 条消息 → {summary[:60]}...", flush=True)
    return {"compressed": 1, "skipped": 0, "messages": len(messages)}
async def compress_loop(provider, interval_minutes: int = 10, room_id: str = "room_default"):
    """独立循环：每 10 分钟扫一次，压 10 分钟前 / 未压缩 ≥10 条的消息"""
    await asyncio.sleep(60)  # 启动后等 60 秒
    while True:
        try:
            await compress_room(provider, room_id=room_id)
        except Exception as e:
            print(f"[Compressor] ⚠️ 循环失败: {e}", flush=True)
        await asyncio.sleep(interval_minutes * 60)
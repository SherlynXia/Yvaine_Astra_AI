# backend/room/compressor.py
"""房间对话压缩：30 分钟前的对话压成 summary，写 conversation_summaries"""

from datetime import datetime, timedelta

from memory import database
import asyncio

_COMPRESS_PROMPT = """把下面这段房间对话概括成 2-4 句话。**务必保留**：
- 谁（用说话人名字）说了什么关键信息
- 时间性信息（"今晚""明天""昨晚""11 月"等原话中的时间）
- 约定、计划、待办、承诺
- 情绪明显或重要的玩笑话
- 直接引用的关键原话（用「」括起来）

要求：
- 不要空泛地说"他们讨论了…"，要具体到"谁说了什么"
- 关键细节（数字、时间、人名）不要省略
- 摘要本身控制在 200 字内

对话：
{conversation}

摘要（直接输出摘要文本，不要 JSON、不要前缀）："""

_compress_lock = asyncio.Lock()

def _select_uncompressed(room_id: str, older_than_minutes: int = 0, limit: int = 50) -> list[dict]:
    """找 room_id 下 created_at < now - older_than_minutes 且 id 不在任何 summary 范围里的消息。
    covered 过滤在 SQL 里先做，再 LIMIT，避免先取 50 条全是已覆盖的导致返回 0。"""
    cutoff = (datetime.now() - timedelta(minutes=older_than_minutes)).isoformat()
    conn = database.get_conn()
    summaries = conn.execute(
        "SELECT start_id, end_id FROM conversation_summaries WHERE room_id = ?",
        (room_id,),
    ).fetchall()

    if not summaries:
        rows = conn.execute(
            "SELECT c.id, c.user_id, c.role, c.content, c.created_at, u.name AS user_name "
            "FROM conversation_history c LEFT JOIN users u ON c.user_id = u.user_id "
            "WHERE c.room_id = ? AND c.created_at < ? "
            "ORDER BY c.id ASC LIMIT ?",
            (room_id, cutoff, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    covered_conditions = " OR ".join("(c.id BETWEEN ? AND ?)" for _ in summaries)
    params: list = [room_id, cutoff]
    for s in summaries:
        params.extend([s["start_id"], s["end_id"]])
    params.append(limit)

    rows = conn.execute(
        f"SELECT c.id, c.user_id, c.role, c.content, c.created_at, u.name AS user_name "
        f"FROM conversation_history c LEFT JOIN users u ON c.user_id = u.user_id "
        f"WHERE c.room_id = ? AND c.created_at < ? AND NOT ({covered_conditions}) "
        f"ORDER BY c.id ASC LIMIT ?",
        params,
    ).fetchall()
    return [dict(r) for r in rows]

def _count_uncompressed(room_id: str) -> int:
    """该房间当前未压缩消息总数（用 covered 集合口径，和 _select_uncompressed 一致）"""
    conn = database.get_conn()
    summaries = conn.execute(
        "SELECT start_id, end_id FROM conversation_summaries WHERE room_id = ?",
        (room_id,),
    ).fetchall()
    if not summaries:
        row = conn.execute(
            "SELECT COUNT(*) FROM conversation_history WHERE room_id = ?",
            (room_id,),
        ).fetchone()
        return row[0] if row else 0

    # 用 UNION of id ranges 的差集（SQL 端算，比 Python 端快）
    covered_conditions = " OR ".join("(id BETWEEN ? AND ?)" for _ in summaries)
    params: list = []
    for s in summaries:
        params.extend([s["start_id"], s["end_id"]])
    row = conn.execute(
        f"SELECT COUNT(*) FROM conversation_history "
        f"WHERE room_id = ? AND NOT ({covered_conditions})",
        [room_id] + params,
    ).fetchone()
    return row[0] if row else 0

def _write_summary(room_id: str, messages: list[dict], summary_text: str) -> None:
    conn = database.get_conn()
    now = database._now()
    expires = (datetime.now() + timedelta(days=1)).isoformat()
    conn.execute(
        "INSERT OR REPLACE INTO conversation_summaries "
        "(summary_id, room_id, start_id, end_id, summary, created_at, expires_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            f"sum_{room_id}_{messages[0]['id']}_{messages[-1]['id']}",
            room_id,
            messages[0]["id"],
            messages[-1]["id"],
            summary_text,
            now,
            expires,
        ),
    )
    conn.commit()


async def compress_room(provider, room_id: str = "room_default",
                        min_messages: int = 5, stale_minutes: int = 10,
                        max_uncompressed: int = 15, keep_recent: int = 5) -> dict:
    """双触发：
    ① 10 分钟前的未压缩 ≥ 5 条 → 压这些
    ② 未压缩总数 ≥ 15 条 → 不管时间，压最早的（总数 - 5）条，保留最新 5 条不压
    """
    stale_messages = _select_uncompressed(room_id, older_than_minutes=stale_minutes, limit=50)
    total_uncompressed = _count_uncompressed(room_id)

    trigger_by_age = len(stale_messages) >= min_messages
    trigger_by_count = total_uncompressed >= max_uncompressed

    if not (trigger_by_age or trigger_by_count):
        return {"compressed": 0, "skipped": total_uncompressed}

    if trigger_by_age:
        messages = stale_messages
        print(f"[Compressor] ⏰ {stale_minutes} 分钟前 {len(stale_messages)} 条 ≥ {min_messages}，触发", flush=True)
    else:
        # 超量兜底：压最早的，保留最新 keep_recent 条
        all_uncompressed = _select_uncompressed(room_id, older_than_minutes=0, limit=50)
        messages = all_uncompressed[:max(0, len(all_uncompressed) - keep_recent)]
        print(f"[Compressor] 🚨 未压缩 {total_uncompressed} 条 ≥ {max_uncompressed}，超量触发，压 {len(messages)} 条（保留最新 {keep_recent} 条）", flush=True)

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
                max_tokens=500,
            )
            print(f"[Compressor] 🔎 调用结果: type={type(raw).__name__} len={len(raw) if raw else 0} prompt_len={len(prompt)}", flush=True)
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
            prompt_version="v2",
            message_id="",
        )
    except Exception as e:
        print(f"[Compressor] ⚠️ trace 埋点失败: {e}", flush=True)

    if not summary or len(summary) < 10:
        print(f"[Compressor] ⚠️ 压缩结果为空（2 次），跳过 | messages={len(messages)} raw={raw[:100]!r}", flush=True)
        return {"compressed": 0, "skipped": len(messages)}

    _write_summary(room_id, messages, summary[:600])
    print(f"[Compressor] 📦 压缩 {len(messages)} 条消息 → {summary[:60]}...", flush=True)
    return {"compressed": 1, "skipped": 0, "messages": len(messages)}

async def maybe_trigger_compress(provider, room_id: str = "room_default",
                                 min_messages: int = 5, stale_minutes: int = 10):
    """轻量触发：10 分钟前的未压缩消息达到阈值就压"""
    if provider is None:
        return
    try:
        stale = _select_uncompressed(room_id, older_than_minutes=stale_minutes, limit=50)
    except Exception as e:
        print(f"[Compressor] ⚠️ 计数失败: {e}", flush=True)
        return
    if len(stale) < min_messages:
        return
    async with _compress_lock:
        stale2 = _select_uncompressed(room_id, older_than_minutes=stale_minutes, limit=50)
        if len(stale2) < min_messages:
            return
        try:
            await compress_room(provider, room_id=room_id, min_messages=min_messages, stale_minutes=stale_minutes)
        except Exception as e:
            print(f"[Compressor] ⚠️ 增量压缩失败: {e}", flush=True)

async def compress_loop(provider, interval_minutes: int = 10, room_id: str = "room_default"):
    """独立循环：每 10 分钟扫一次。加 _compress_lock 避免和 maybe_trigger_compress 并发撞 UNIQUE。"""
    await asyncio.sleep(60)
    while True:
        try:
            async with _compress_lock:
                await compress_room(provider, room_id=room_id)
        except Exception as e:
            print(f"[Compressor] ⚠️ 循环失败: {e}", flush=True)
        await asyncio.sleep(interval_minutes * 60)
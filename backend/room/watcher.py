# backend/room/watcher.py
"""房间观察：对 is_addressed_to_ai=0 的消息判断 AI 该不该插话，只打标不执行"""

from memory import database

_WATCH_PROMPT = """你是渊鸢，一个 AI 旅伴，正在一个多人聊天房间里。下面这段是房间里最近发生的对话（"渊鸢（你）"是你自己说的话）：

{recent_context}

最后一条是 {speaker} 说的：「{message}」

判断：此刻你应该插话吗？

【应该插话】
- **上一条是"渊鸢（你）"说的，这条是在回应你（夸奖/吐槽/追问/接话）**
- 有人在问房间里的问题、需要帮忙的事
- 有人情绪明显需要回应
- 有人在讨论你之前提过的事、或提到你

【不要插话】
- 两个人之间纯粹的私人对话（上一条不是你说的）
- 只是闲聊，没提到你，也没需要帮忙
- 已经有人回应过、话题在自然收尾

输出严格 JSON 数组（即使 1 条也必须用 [] 包裹，不要单独输出对象）：
[{{"should_respond": 0 或 1, "reason": "一句话原因（20字内）"}}]

示例：
- 应该插话 → [{{"should_respond": 1, "reason": "对方在追问我的回答"}}]
- 不该插话 → [{{"should_respond": 0, "reason": "两人私人对话"}}]

JSON："""


def _get_recent_context(room_id: str, conv_id: int, limit: int = 6) -> list[dict]:
    conn = database.get_conn()
    rows = conn.execute(
        "SELECT c.id, c.user_id, c.role, c.content, c.created_at, u.name AS user_name "
        "FROM conversation_history c LEFT JOIN users u ON c.user_id = u.user_id "
        "WHERE c.room_id = ? AND c.id <= ? ORDER BY c.id DESC LIMIT ?",
        (room_id, conv_id, limit),
    ).fetchall()
    return [dict(r) for r in reversed(rows)]


async def mark_should_respond(
    provider,
    conv_id: int,
    speaker_name: str,
    message: str,
    room_id: str = "room_default",
) -> int | None:
    """对一条 to_user / to_all / unknown 的消息判断 AI 该不该插话，写 should_ai_respond"""
    if provider is None:
        return None

    context_rows = _get_recent_context(room_id, conv_id, limit=6)
    if not context_rows:
        return None

    lines = []
    for r in context_rows:
        if r["role"] == "assistant":
            name = "渊鸢（你）"
        else:
            name = r.get("user_name") or r["user_id"][:8]
        content = (r["content"] or "").replace("\n", " ").strip()[:100]
        lines.append(f"{name}：{content}")
    recent_context = "\n".join(lines)

    prompt = _WATCH_PROMPT.format(
        recent_context=recent_context,
        speaker=speaker_name,
        message=message[:200],
    )

    try:
        raw = await provider.chat(
            [{"role": "user", "content": prompt}],
            temperature=0.3,
            max_tokens=200,
        )
    except Exception as e:
        print(f"[Watcher] ⚠️ LLM 调用失败: {e}", flush=True)
        return None

    if not raw or not raw.strip():
        return None

    # 解析 JSON
    import json
    import re
    text = raw.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)

    items = None
    # 优先数组
    start = text.find("[")
    end = text.rfind("]")
    if start >= 0 and end > start:
        try:
            items = json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            items = None

    # 回退：单个 JSON 对象
    if not items:
        obj_start = text.find("{")
        obj_end = text.rfind("}")
        if obj_start >= 0 and obj_end > obj_start:
            try:
                obj = json.loads(text[obj_start:obj_end + 1])
                items = [obj]
            except json.JSONDecodeError:
                pass

    if not items or not isinstance(items[0], dict):
        print(f"[Watcher] ⚠️ 解析失败: {raw[:100]!r}", flush=True)
        return None

    should = int(items[0].get("should_respond", 0))
    reason = str(items[0].get("reason", ""))[:60]

    # 写回 conversation_history
    conn = database.get_conn()
    conn.execute(
        "UPDATE conversation_history SET should_ai_respond = ? WHERE id = ?",
        (should, conv_id),
    )
    conn.commit()

    # 埋点
    try:
        database.insert_llm_trace(
            task_type="watcher",
            model=type(provider).__name__,
            prompt=prompt,
            response=raw,
            parsed_ok=1,
            prompt_version="v1",
            message_id="",
        )
    except Exception as e:
        print(f"[Watcher] ⚠️ trace 埋点失败: {e}", flush=True)

    print(
        f"[Watcher] 👁️ 插话判断: should_respond={should} | {reason} | {message[:40]!r}",
        flush=True,
    )
    return should
# backend/proactive/social.py
"""社交型主动：看环境状态（沉默/情绪/时段）→ 判断 AI 该不该主动开口"""

import asyncio
from datetime import datetime
from typing import TYPE_CHECKING

from memory import database

if TYPE_CHECKING:
    from proactive.connections import ConnectionRegistry


_SCAN_INTERVAL = 5 * 60
_SILENCE_MIN_FOR_JUDGE = 5


_SOCIAL_PROMPT = """你是渊鸢，一个 AI 旅伴。房间里最近的对话记录：

{recent_conversation}

【房间状态】
- 当前时间：{current_time}
- 活跃成员：{active_members}
- 最后一条消息距今：{silence_minutes} 分钟
- 你上次主动说话距今：{ai_active_minutes} 分钟
- 你上次回复用户距今：{ai_reply_minutes} 分钟
- 最近话题摘要：{recent_summaries}

判断：此刻你是否该**主动**开口？

【该开口】
- 房间安静了一会儿（≥ 10 分钟），你想找话题
- 某人的情绪持续低落，你想关心
- 深夜（23:00-07:00）：适合关心（"还没睡？注意休息"），不聊重的话题
- 早上（07:00-09:00）：适合问候
- 之前提到的事有了后续，可以跟进

【不该开口】
- 别人正在热聊（最后消息 < 5 分钟）→ 不另起话题
- 你刚主动说过话（< 15 分钟）→ 不连续开口
- 你刚回复过用户（< 5 分钟）→ 用户可能还在对话中
- 没有合适的切入角度 → 不勉强

输出严格 JSON：
{{"should_speak": 0或1, "reason": "20字内", "topic_hint": "10字内（should_speak=1时填）"}}

JSON："""


async def social_loop(provider, registry: "ConnectionRegistry", interval_seconds: int = _SCAN_INTERVAL):
    await asyncio.sleep(60)
    while True:
        try:
            await scan_and_fire(provider, registry)
        except Exception as e:
            import traceback
            print(f"[Social] ⚠️ 扫描失败: {e}", flush=True)
            traceback.print_exc()
        await asyncio.sleep(interval_seconds)


async def scan_and_fire(provider, registry: "ConnectionRegistry") -> bool:
    if provider is None:
        return False

    room_id = "room_default"
    connections = registry.get(room_id)
    if not connections:
        return False
    # 房间 30 分钟内没有活跃成员（没人说过话）→ 没人活跃 → skip
    # （用户关闭程序/刚打开还没说话 → last_seen_at 还是 1970 → list_active_members 空）
    active = database.list_active_members(room_id, active_minutes=30)
    if not active:
        print(f"[Social] ⏭️ 房间 30 分钟内无活跃成员，跳过", flush=True)
        return False

    conn = database.get_conn()
    rows = conn.execute(
        "SELECT c.user_id, c.role, c.content, c.created_at, u.name AS user_name "
        "FROM conversation_history c LEFT JOIN users u ON c.user_id = u.user_id "
        "WHERE c.room_id = ? AND c.created_at > datetime('now', '-10 minutes') "
        "ORDER BY c.id DESC LIMIT 20",
        (room_id,),
    ).fetchall()
    msgs = [dict(r) for r in reversed(rows)]

    silence_minutes = 999.0
    if msgs:
        try:
            last_dt = datetime.fromisoformat(msgs[-1]["created_at"])
            silence_minutes = (datetime.now() - last_dt).total_seconds() / 60
        except Exception:
            pass

    # 代码前置：热聊中 → skip
    if silence_minutes < _SILENCE_MIN_FOR_JUDGE:
        return False

    # 代码前置 1：AI 最近 15 分钟内主动说过话（proactive，user_id='ai_self'）→ skip
    # AI 最近回复过用户（to_ai，user_id=用户）不算"主动说过话"，但 5 分钟内跳过（用户可能还在对话）
    last_ai_active_min = 999.0
    last_ai_reply_min = 999.0
    for m in reversed(msgs):
        try:
            dt = datetime.fromisoformat(m["created_at"])
        except Exception:
            continue
        gap = (datetime.now() - dt).total_seconds() / 60
        if m["role"] == "assistant":
            if m["user_id"] == "ai_self" and last_ai_active_min > 900:
                last_ai_active_min = gap
            elif m["user_id"] != "ai_self" and last_ai_reply_min > 900:
                last_ai_reply_min = gap

    if last_ai_active_min < 15:
        print(f"[Social] ⏭️ AI 主动说话才 {last_ai_active_min:.1f} 分钟，跳过", flush=True)
        return False
    if last_ai_reply_min < 5:
        print(f"[Social] ⏭️ AI 刚回复用户 {last_ai_reply_min:.1f} 分钟，跳过", flush=True)
        return False

    # 深夜不 skip，只在 prompt 里说明「深夜适合关心」
    lines = []
    for m in msgs[-15:]:
        name = m["user_name"] or ("渊鸢" if m["role"] == "assistant" else m["user_id"][:8])
        content = (m["content"] or "").replace("\n", " ").strip()[:80]
        lines.append(f"{name}：{content}")
    recent_conversation = "\n".join(lines) if lines else "（最近 10 分钟没有对话）"

    active_members = "、".join(c.user_name for c in connections) or "（无）"

    summaries = conn.execute(
        "SELECT summary FROM conversation_summaries WHERE room_id = ? "
        "ORDER BY created_at DESC LIMIT 3",
        (room_id,),
    ).fetchall()
    recent_summaries = "\n".join(f"- {s['summary'][:100]}" for s in summaries) or "（无）"

    prompt = _SOCIAL_PROMPT.format(
        recent_conversation=recent_conversation,
        current_time=datetime.now().strftime("%Y-%m-%d %H:%M"),
        active_members=active_members,
        silence_minutes=f"{silence_minutes:.0f}",
        ai_active_minutes=f"{last_ai_active_min:.0f}" if last_ai_active_min < 900 else "很久以前",
        ai_reply_minutes=f"{last_ai_reply_min:.0f}" if last_ai_reply_min < 900 else "很久以前",
        recent_summaries=recent_summaries,
    )

    raw = ""
    try:
        raw = await provider.chat(
            [{"role": "user", "content": prompt}],
            temperature=0.5,
            max_tokens=300,
        )
    except Exception as e:
        print(f"[Social] ⚠️ LLM 调用失败: {e}", flush=True)
        return False

    if not raw or not raw.strip():
        return False

    import json, re
    text = raw.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        print(f"[Social] ⚠️ 解析失败: {raw[:80]!r}", flush=True)
        return False
    try:
        obj = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        # 兜底：正则拿 should_speak（被截断也能判断）
        import re as _re
        m = _re.search(r'"should_speak"\s*:\s*([01])', raw)
        if m:
            should = int(m.group(1))
            print(f"[Social] 👁️ 判断(兜底): should_speak={should}（JSON 截断）", flush=True)
            if should != 1:
                return False
            # should=1 但 JSON 截断 → 缺 topic_hint，用空让 AI 自己发挥
            obj = {"should_speak": 1, "reason": "", "topic_hint": ""}
        else:
            print(f"[Social] ⚠️ JSON 解析失败: {raw[:80]!r}", flush=True)
            return False

    should = int(obj.get("should_speak", 0))
    reason = str(obj.get("reason", ""))[:60]
    topic_hint = str(obj.get("topic_hint", ""))[:30]

    print(f"[Social] 👁️ 判断: should_speak={should} | {reason} | topic={topic_hint!r}", flush=True)

    if should != 1:
        return False

    speaker = {"user_id": "ai_self", "user_name": "渊鸢", "session_id": "proactive"}

    note = (
        f"（你注意到房间里安静了一会儿（{silence_minutes:.0f} 分钟），想主动找话题聊两句。"
        f"话题方向：{topic_hint or '自然切入'}。自然一点，别突兀。）"
    )

    from proactive.scheduler import schedule
    message_id = f"social_{int(datetime.now().timestamp())}"

    ok = await schedule(
        kind="social",
        room_id=room_id,
        target_users=[c.user_id for c in connections],
        speaker=speaker,
        note=note,
        message_id=message_id,
        user_message=topic_hint or "（主动找话题）",
        marker=None,
        skip_memory=True,
        wait_for_lock=False,
        reply_target="all",     # ← 对房间广播
    )
    return ok
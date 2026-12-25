# backend/proactive/reminders.py
"""任务型主动：扫 user_memories 到期 event，向 subject 用户推送提醒"""

import asyncio
from typing import TYPE_CHECKING

from memory import database
from core.chat_service import ChatService
from core.sentence_buffer import SentenceBuffer
from core.constants import EMOTION_MAP
from tts import TTSService
from feedback.manager import cache_pending, save_auto_candidate

if TYPE_CHECKING:
    from proactive.connections import ConnectionRegistry


_SCAN_INTERVAL_SECONDS = 60


async def reminder_loop(
    provider,
    registry: "ConnectionRegistry",
    interval_seconds: int = 60,
):
    """动态 sleep：最近一条待办快到点时提前醒，否则按默认间隔"""
    from datetime import datetime
    await asyncio.sleep(30)   # 启动后等 30s，避开预热
    while True:
        try:
            await scan_and_fire(provider, registry)
        except Exception as e:
            import traceback
            print(f"[Reminder] ⚠️ 扫描失败: {e}", flush=True)
            traceback.print_exc()
        # 计算下一个最近触发时间，动态 sleep
        try:
            next_time = database.get_next_reminder_trigger_time()
            if next_time:
                delay = (next_time - datetime.now()).total_seconds()
                sleep_sec = max(1, min(delay, interval_seconds))
                print(f"[Reminder] ⏳ 下次检查 {sleep_sec:.0f}s 后（最近触发：{next_time.strftime('%H:%M:%S')}）", flush=True)
            else:
                sleep_sec = interval_seconds
        except Exception:
            sleep_sec = interval_seconds
        await asyncio.sleep(sleep_sec)


async def scan_and_fire(provider, registry: "ConnectionRegistry") -> int:
    """扫到期提醒并逐个触发。返回触发数量。"""
    if provider is None:
        return 0
    due = database.list_due_reminders()
    if not due:
        return 0
    print(f"[Reminder] 🔔 发现 {len(due)} 条到期提醒", flush=True)
    fired = 0
    for mem in due:
        try:
            ok = await _fire_reminder(mem, registry)
            if ok:
                fired += 1
        except Exception as e:
            import traceback
            print(f"[Reminder] ⚠️ 推送失败 {mem.get('memory_id')}: {e}", flush=True)
            traceback.print_exc()
    return fired


async def _fire_reminder(mem: dict, registry: "ConnectionRegistry") -> bool:
    memory_id = mem["memory_id"]
    subject_id = mem.get("subject_id")
    owner_id = mem.get("user_id")
    content = mem.get("content") or ""

    target_uid = subject_id if (subject_id and subject_id != "ai_self") else owner_id
    if not target_uid:
        return False

    room_id = database.get_user_current_room(target_uid) or "room_default"
    connections = registry.get(room_id)
    target_conns = [c for c in connections if c.user_id == target_uid]
    if not target_conns:
        print(f"[Reminder] ⏭️ 目标用户 {target_uid[:8]} 不在线，跳过 memory={memory_id}", flush=True)
        return False

    target = target_conns[0]
    user_name = target.user_name

    owner_name = ""
    if owner_id and owner_id != target_uid:
        try:
            owner_row = database.get_or_create_user(owner_id)
            owner_name = owner_row.get("name") or owner_id[:8]
        except Exception:
            owner_name = owner_id[:8]

    if owner_name and owner_name != user_name:
        note = (
            f"（你注意到有一件待办到点了：{content}。"
            f"这条是 {owner_name} 托你提醒 {user_name} 的。"
            f"自然提醒一下 {user_name}，可以提一句是 {owner_name} 让你提醒的。）"
        )
    else:
        note = f"（你注意到有一件待办到点了：{content}。自然提醒一下 {user_name}。）"

    message_id = f"reminder_{memory_id}"

    async def _on_complete(ok: bool):
        if ok:
            database.mark_reminder_sent(memory_id)

    from proactive.scheduler import schedule
    return await schedule(
        kind="reminder",
        room_id=room_id,
        target_users=[target_uid],
        speaker={"user_id": "ai_self", "user_name": "渊鸢", "session_id": "proactive"},
        note=note,
        message_id=message_id,
        user_message=content,
        marker=memory_id,
        skip_memory=True,
        wait_for_lock=True,
        on_complete=_on_complete,
        reply_target="user",
        reply_target_name=user_name,     # ← 被提醒人的名字
    )
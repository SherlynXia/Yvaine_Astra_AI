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

    # 目标用户：subject 不是 ai_self → 推 subject；否则推发起者
    target_uid = subject_id if (subject_id and subject_id != "ai_self") else owner_id
    if not target_uid:
        print(f"[Reminder] ⚠️ 找不到目标用户 memory={memory_id}", flush=True)
        return False

    # 找目标用户当前所在房间
    room_id = database.get_user_current_room(target_uid) or "room_default"

    # 找目标用户的活跃连接
    connections = registry.get(room_id)
    target_conns = [c for c in connections if c.user_id == target_uid]
    if not target_conns:
        print(f"[Reminder] ⏭️ 目标用户 {target_uid[:8]} 不在线，跳过 memory={memory_id}", flush=True)
        return False

    target = target_conns[0]
    session_id = target.session_id
    user_name = target.user_name

    # 抢全局锁：无限等（reminder 不冷却，不该因 AI 忙就跳过）
    # 查托付人名字（owner != target 时才有意义）
    owner_name = ""
    if owner_id and owner_id != target_uid:
        try:
            owner_row = database.get_or_create_user(owner_id)
            owner_name = owner_row.get("name") or owner_id[:8]
        except Exception:
            owner_name = owner_id[:8]

    lock = ChatService._get_global_lock()
    await lock.acquire()
    try:
        # 二次检查（避免和别的路径并发重复触发）
        mem_fresh = database.get_user_memory(memory_id)
        if not mem_fresh or mem_fresh.get("proactive_reminded_at"):
            return False

        message_id = f"reminder_{memory_id}"
        buf = SentenceBuffer()
        sentences: list[str] = []
        emotion = "冷静"
        actions: list[str] = []

        async for event in ChatService.chat_stream(
            content, session_id, message_id=message_id,
            addressed_to="to_ai",
            target_user_id=target_uid,
            sem_cache=None,
            no_reply=False,
            room_id=room_id,
            reminder_memory_id=memory_id,
            proactive_speaker={
                "user_id": target_uid,
                "user_name": user_name,
                "session_id": session_id,
            },
            caller_holds_lock=True,
            skip_memory=True,
            reminder_owner_name=owner_name,
        ):
            if event["type"] == "chunk":
                sentences.extend(buf.feed(event["text"]))
            elif event["type"] == "final":
                emotion = event["emotion"]
                actions = event.get("actions", [])
                tail = buf.flush()
                if tail:
                    sentences.append(tail)
                # 兜底：chunks 全空但 final 有 text（比如 Stream 失败 fallback）
                if not sentences and event.get("text"):
                    sentences.append(event["text"])

        full_reply = "".join(sentences) if sentences else ""
        if not full_reply.strip():
            print(f"[Reminder] ⚠️ 空回复，跳过（不标记，下轮重试） memory={memory_id}", flush=True)
            return False

        # 写入 conversation_history（reminder 的 assistant 回复）
        try:
            database.append_conversation(
                session_id=session_id,
                user_id=target_uid,
                role="assistant",
                content=full_reply,
                room_id=room_id,
                is_addressed_to_ai=1,
            )
        except Exception as e:
            print(f"[Reminder] ⚠️ 写入房间历史失败: {e}", flush=True)

        # 反馈缓存 + 自动候选
        tts_emotion = EMOTION_MAP.get(emotion, "")
        feedback_context = {
            "message_id": message_id,
            "session_id": session_id,
            "user_id": target_uid,
            "user_message": content,
            "ai_reply": full_reply,
            "emotion": emotion,
            "tts_emotion": tts_emotion,
        }
        try:
            cache_pending(message_id, feedback_context)
            save_auto_candidate(feedback_context)
        except Exception as e:
            print(f"[Reminder] ⚠️ 反馈缓存失败: {e}", flush=True)

        print(f"[Reminder] 🔔 {full_reply[:60]}... | 情绪: {emotion}", flush=True)

        # 推送 message
        for conn in target_conns:
            try:
                await conn.ws.send_json({
                    "type": "message",
                    "text": full_reply,
                    "emotion": emotion,
                    "actions": actions,
                    "sessionId": conn.session_id,
                    "messageId": message_id,
                    "proactive": True,
                    "reminder": True,
                })
            except Exception as e:
                print(f"[Reminder] ⚠️ 文本推送失败 {conn.user_name}: {e}", flush=True)

        # 逐句 TTS
        total = len(sentences)
        for idx, sentence in enumerate(sentences):
            try:
                tts_result = await TTSService.synthesize_with_phonemes(
                    sentence, emotion=tts_emotion
                )
            except Exception as e:
                print(f"[Reminder] ⚠️ TTS 失败 sentence {idx}: {e}", flush=True)
                continue
            if not tts_result.audio_base64:
                continue
            payload = {
                "type": "audio",
                "audioBase64": tts_result.audio_base64,
                "phonemes": [p.to_dict() for p in tts_result.phonemes] if tts_result.phonemes else None,
                "words": [w.to_dict() for w in tts_result.words] if tts_result.words else None,
                "durationMs": tts_result.duration_ms,
                "sequenceIndex": idx,
                "isLastChunk": idx == total - 1,
            }
            for conn in target_conns:
                try:
                    await conn.ws.send_json(payload)
                except Exception as e:
                    print(f"[Reminder] ⚠️ 音频推送失败: {e}", flush=True)

        # 推送成功后标记已发（放在最后，确保推送成功才标记）
        database.mark_reminder_sent(memory_id)
        print(f"[Reminder] ✅ 提醒完成 memory={memory_id}", flush=True)
        return True
    finally:
        lock.release()
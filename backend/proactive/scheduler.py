# backend/proactive/scheduler.py
"""统一操作层：所有 proactive 触发（插话/提醒/社交）都走这里。
只负责「锁/冷却/chat_stream/推送/反馈/TTS」，触发判断留给各 trigger。"""

import asyncio
import time
from typing import Callable

from memory import database
from core.chat_service import ChatService
from core.sentence_buffer import SentenceBuffer
from core.constants import EMOTION_MAP
from tts import TTSService
from feedback.manager import cache_pending, save_auto_candidate


_COOLDOWN_INTERJECT = 15          # 插话：15 秒
_COOLDOWN_SOCIAL = 15 * 60        # 社交：15 分钟
_last_interject_at: float = 0.0
_last_social_at: float = 0.0
_cooldown_lock = asyncio.Lock()


async def check_cooldown(kind: str) -> bool:
    async with _cooldown_lock:
        now = time.monotonic()
        if kind == "interject":
            return (now - _last_interject_at) >= _COOLDOWN_INTERJECT
        if kind == "social":
            return (now - _last_social_at) >= _COOLDOWN_SOCIAL
        return True   # reminder 不冷却


async def mark_cooldown(kind: str) -> None:
    global _last_interject_at, _last_social_at
    async with _cooldown_lock:
        now = time.monotonic()
        if kind == "interject":
            _last_interject_at = now
        elif kind == "social":
            _last_social_at = now


async def schedule(
    kind: str,
    room_id: str,
    target_users: list[str],
    speaker: dict,
    note: str,
    message_id: str,
    user_message: str = "",
    marker: str | int | None = None,
    skip_memory: bool = False,
    wait_for_lock: bool = True,
    on_complete: Callable | None = None,
    reply_target: str = "user",         # ← 新增
    reply_target_name: str = "",        # ← 新增
) -> bool:
    # 1. 冷却
    if kind in ("interject", "social"):
        if not await check_cooldown(kind):
            print(f"[Scheduler] ⏭️ {kind} 冷却中，跳过", flush=True)
            return False

    # 2. 抢锁
    lock = ChatService._get_global_lock()
    if wait_for_lock:
        await lock.acquire()
    else:
        try:
            await asyncio.wait_for(lock.acquire(), timeout=0.05)
        except asyncio.TimeoutError:
            print(f"[Scheduler] ⏭️ AI 忙，跳过 {kind}", flush=True)
            return False

    try:
        await mark_cooldown(kind)

        # 3. 调 chat_stream（三路参数都兼容）
        buf = SentenceBuffer()
        sentences: list[str] = []
        emotion = "冷静"
        actions: list[str] = []

        cs_kwargs = dict(
            session_id=speaker["session_id"],
            message_id=message_id,
            addressed_to="to_ai",
            target_user_id=speaker["user_id"],
            sem_cache=None,
            room_id=room_id,
            proactive_speaker=speaker,
            caller_holds_lock=True,
            skip_memory=skip_memory,
            proactive_note=note,
            reply_target=reply_target,              # ← 新增
            reply_target_name=reply_target_name,    # ← 新增
        )
        if kind == "interject":
            cs_kwargs["proactive_conv_id"] = marker
        elif kind == "reminder":
            cs_kwargs["reminder_memory_id"] = marker

        async for event in ChatService.chat_stream(user_message, **cs_kwargs):
            if event["type"] == "chunk":
                sentences.extend(buf.feed(event["text"]))
            elif event["type"] == "final":
                emotion = event["emotion"]
                actions = event.get("actions", [])
                tail = buf.flush()
                if tail:
                    sentences.append(tail)
                if not sentences and event.get("text"):
                    sentences.append(event["text"])

        full_reply = "".join(sentences) if sentences else ""
        if not full_reply.strip():
            print(f"[Scheduler] ⚠️ 空回复，跳过推送 kind={kind}", flush=True)
            if on_complete:
                await on_complete(False)
            return False

        # 4. 写 conversation_history（assistant 挂 speaker 名下）
        try:
            database.append_conversation(
                session_id=speaker["session_id"],
                user_id=speaker["user_id"],
                role="assistant",
                content=full_reply,
                room_id=room_id,
                is_addressed_to_ai=1,
            )
        except Exception as e:
            print(f"[Scheduler] ⚠️ 写房间历史失败: {e}", flush=True)

        # 5. 反馈缓存 + 自动候选
        tts_emotion = EMOTION_MAP.get(emotion, "")
        feedback_context = {
            "message_id": message_id,
            "session_id": speaker["session_id"],
            "user_id": speaker["user_id"],
            "user_message": user_message,
            "ai_reply": full_reply,
            "emotion": emotion,
            "tts_emotion": tts_emotion,
        }
        try:
            cache_pending(message_id, feedback_context)
            save_auto_candidate(feedback_context)
        except Exception as e:
            print(f"[Scheduler] ⚠️ 反馈缓存失败: {e}", flush=True)

        print(f"[Scheduler] 🌸 {kind}: {full_reply[:60]}... | 情绪: {emotion}", flush=True)

        # 6. 推送
        from proactive.connections import registry
        connections = registry.get(room_id)
        target_conns = [c for c in connections if c.user_id in target_users]
        if not target_conns:
            print(f"[Scheduler] ⚠️ 目标连接消失 kind={kind}", flush=True)
            return False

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
                    "proactiveKind": kind,
                })
            except Exception as e:
                print(f"[Scheduler] ⚠️ 文本推送失败 {conn.user_name}: {e}", flush=True)

        # 7. TTS
        total = len(sentences)
        for idx, sentence in enumerate(sentences):
            try:
                tts_result = await TTSService.synthesize_with_phonemes(sentence, emotion=tts_emotion)
            except Exception as e:
                print(f"[Scheduler] ⚠️ TTS 失败 sentence {idx}: {e}", flush=True)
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
                    print(f"[Scheduler] ⚠️ 音频推送失败: {e}", flush=True)

        print(f"[Scheduler] ✅ {kind} 完成 message={message_id}", flush=True)
        if on_complete:
            await on_complete(True)
        return True
    finally:
        lock.release()
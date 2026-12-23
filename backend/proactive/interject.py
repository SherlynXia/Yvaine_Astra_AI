# backend/proactive/interject.py
import asyncio
import time
from typing import TYPE_CHECKING

from memory import database
from core.chat_service import ChatService
from core.sentence_buffer import SentenceBuffer
from core.constants import EMOTION_MAP
from tts import TTSService
from feedback.manager import cache_pending, save_auto_candidate

if TYPE_CHECKING:
    from proactive.connections import ConnectionRegistry

# ===== 全局冷却配置 =====
_PROACTIVE_COOLDOWN_SECONDS = 15   # AI 插话后全局冷却秒数，可按体感调
_last_proactive_at: float = 0.0
_cooldown_lock = asyncio.Lock()


async def _check_cooldown() -> bool:
    """True 表示可插话（不在冷却期内）"""
    async with _cooldown_lock:
        return (time.monotonic() - _last_proactive_at) >= _PROACTIVE_COOLDOWN_SECONDS


async def _mark_proactive_started() -> None:
    async with _cooldown_lock:
        global _last_proactive_at
        _last_proactive_at = time.monotonic()


async def maybe_interject(
    room_id: str,
    conv_id: int,
    registry: "ConnectionRegistry",
) -> None:
    if not registry.room_has_connection(room_id):
        print(f"[Proactive] ⏭️ 房间无连接，跳过插话 conv={conv_id}", flush=True)
        return
    if ChatService._tool_provider is None:
        return

    if not await _check_cooldown():
        print(f"[Proactive] ⏭️ 全局冷却中（{_PROACTIVE_COOLDOWN_SECONDS}s），跳过 conv={conv_id}", flush=True)
        return

    lock = ChatService._get_global_lock()
    try:
        await asyncio.wait_for(lock.acquire(), timeout=0.05)
    except asyncio.TimeoutError:
        print(f"[Proactive] ⏭️ AI 忙，跳过插话 conv={conv_id}", flush=True)
        return

    # 抢到锁后立刻打冷却时间戳（失败也算"插过"，避免死循环重试）
    await _mark_proactive_started()

    try:
        await _do_interject(room_id, conv_id, registry)
    except Exception as e:
        import traceback
        print(f"[Proactive] ⚠️ 插话失败 conv={conv_id}: {e}", flush=True)
        traceback.print_exc()
    finally:
        lock.release()


async def _do_interject(
    room_id: str,
    conv_id: int,
    registry: "ConnectionRegistry",
) -> None:
    trigger = database.get_conversation(conv_id)
    if not trigger:
        print(f"[Proactive] ⚠️ 找不到 conv={conv_id}", flush=True)
        return

    user_id = trigger["user_id"]
    user_name = trigger.get("user_name") or user_id[:8]
    session_id = trigger["session_id"]
    message = trigger["content"]

    print(f"[Proactive] 💬 插话触发 conv={conv_id} | {user_name}: {message[:40]!r}", flush=True)

    message_id = f"proactive_{conv_id}"
    buf = SentenceBuffer()
    sentences: list[str] = []
    emotion = "冷静"
    actions: list[str] = []

    async for event in ChatService.chat_stream(
        message, session_id, message_id=message_id,
        addressed_to="to_ai",
        target_user_id=user_id,
        sem_cache=None,
        no_reply=False,
        room_id=room_id, 
        proactive_conv_id=conv_id,
        proactive_speaker={
            "user_id": user_id,
            "user_name": user_name,
            "session_id": session_id,
        },
        caller_holds_lock=True,   # ← 锁已经在 maybe_interject 里拿了
    ):
        if event["type"] == "chunk":
            sentences.extend(buf.feed(event["text"]))
        elif event["type"] == "final":
            emotion = event["emotion"]
            actions = event.get("actions", [])
            tail = buf.flush()
            if tail:
                sentences.append(tail)

    full_reply = "".join(sentences) if sentences else ""

    if not full_reply.strip():
        print(f"[Proactive] ⚠️ 空回复，跳过推送 conv={conv_id}", flush=True)
        return

    # ===== 写入 conversation_history（修复：插话不被房间历史/压缩看到） =====
    try:
        database.append_conversation(
            session_id=session_id,
            user_id=user_id,
            role="assistant",
            content=full_reply,
            room_id=room_id,
            is_addressed_to_ai=1,
        )
    except Exception as e:
        print(f"[Proactive] ⚠️ 写入房间历史失败 conv={conv_id}: {e}", flush=True)

     # 插话落地后立刻检查是否需要压缩
    try:
        from room.compressor import maybe_trigger_compress
        asyncio.create_task(
            maybe_trigger_compress(ChatService._tool_provider, room_id)
        )
    except Exception as e:
        print(f"[Proactive] ⚠️ 压缩触发失败: {e}", flush=True)

    # ===== 反馈缓存 + 自动候选 =====
    tts_emotion = EMOTION_MAP.get(emotion, "")
    feedback_context = {
        "message_id": message_id,
        "session_id": session_id,
        "user_id": user_id,
        "user_message": message,          # 触发者原话（不是 proactive_note）
        "ai_reply": full_reply,
        "emotion": emotion,
        "tts_emotion": tts_emotion,
    }
    cache_pending(message_id, feedback_context)
    save_auto_candidate(feedback_context)

    print(f"[Proactive] 🌸 {full_reply[:60]}... | 情绪: {emotion}", flush=True)

    connections = registry.get(room_id)
    if not connections:
        print(f"[Proactive] ⚠️ 推送时连接已消失 conv={conv_id}", flush=True)
        return

    for conn in connections:
        try:
            await conn.ws.send_json({
                "type": "message",
                "text": full_reply,
                "emotion": emotion,
                "actions": actions,
                "sessionId": conn.session_id,
                "messageId": message_id,
                "proactive": True,
            })
        except Exception as e:
            print(f"[Proactive] ⚠️ 文本推送失败 {conn.user_name}: {e}", flush=True)

    total = len(sentences)
    for idx, sentence in enumerate(sentences):
        try:
            tts_result = await TTSService.synthesize_with_phonemes(
                sentence, emotion=tts_emotion
            )
        except Exception as e:
            print(f"[Proactive] ⚠️ TTS 失败 sentence {idx}: {e}", flush=True)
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
        for conn in connections:
            try:
                await conn.ws.send_json(payload)
            except Exception as e:
                print(f"[Proactive] ⚠️ 音频推送失败 {conn.user_name}: {e}", flush=True)

    print(f"[Proactive] ✅ 插话完成 conv={conv_id}", flush=True)
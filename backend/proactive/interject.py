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

    trigger = database.get_conversation(conv_id)
    if not trigger:
        print(f"[Proactive] ⚠️ 找不到 conv={conv_id}", flush=True)
        return

    user_id = trigger["user_id"]
    user_name = trigger.get("user_name") or user_id[:8]
    message = trigger["content"]

    note = f"（你注意到 {user_name} 刚才在房间里说：{message}，想自然地插一句。）"
    message_id = f"proactive_{conv_id}"

    # speaker 统一 ai_self + session_id="proactive"（AI 主动对话统一上下文流）
    from proactive.scheduler import schedule
    await schedule(
        kind="interject",
        room_id=room_id,
        target_users=[c.user_id for c in registry.get(room_id)],
        speaker={"user_id": "ai_self", "user_name": "渊鸢", "session_id": "proactive"},
        note=note,
        message_id=message_id,
        user_message=message,
        marker=conv_id,
        skip_memory=False,
        wait_for_lock=False,
        reply_target="all",     # ← 插话对房间广播
    )
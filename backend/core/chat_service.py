# backend/core/chat_service.py
"""对话服务 — 编排层：记忆检索 + LLM 流式 + 动作/对白分离 + 情绪解析 + 记忆提取"""

import asyncio
import re
import uuid
from datetime import datetime

from llm.base import LLMProvider
from memory.short_term import ConversationStore
from memory import extractor, retriever, user_manager, relationship, database
from core.action_parser import ActionParser, map_action_to_live2d


class ChatService:
    """对话服务：注入 LLMProvider 即可工作"""

    _chat_provider: LLMProvider | None = None
    _tool_provider: LLMProvider | None = None
    _system_prompt: str = ""
    _relation_asked: dict[str, set[str]] = {}     # session_id → 问过的名字集合
    _relation_pending: dict[str, str] = {}        # session_id → 待回答的目标名字
    # key = f"{session_id}:{user_id}"
    conversations: dict[str, ConversationStore] = {}
    _global_lock: asyncio.Lock | None = None

    # ========== 配置 ==========

    @classmethod
    def configure(cls, provider: LLMProvider | None, system_prompt: str,
                  tool_provider: LLMProvider | None = None) -> None:
        cls._chat_provider = provider
        cls._tool_provider = tool_provider or provider
        cls._system_prompt = system_prompt
        if provider is None:
            print("[Chat] ⚠️ 未配置 LLM Provider，对话将不可用", flush=True)
        else:
            print(f"[Chat] ✅ LLM Provider 已就绪: {type(provider).__name__}", flush=True)

    # ========== 内部工具 ==========

    @classmethod
    def _get_or_create_conv(cls, session_id: str, user_id: str, room_id: str = "room_default") -> ConversationStore:
        conv_key = f"ai:{user_id}"   # 对话对象维度，跨连接持久
        if conv_key not in cls.conversations:
            conv = ConversationStore(
                max_turns=10, system_prompt=cls._system_prompt,
            )
            conv.bind(session_id, user_id, room_id=room_id)
            cls.conversations[conv_key] = conv
            print(f"[Chat] 🆕 新建会话: {conv_key} room={room_id}", flush=True)
        return cls.conversations[conv_key]

    @classmethod
    def _get_global_lock(cls) -> asyncio.Lock:
        """全局串行锁：AI 唯一，同一时刻只处理一件事"""
        if cls._global_lock is None:
            cls._global_lock = asyncio.Lock()
        return cls._global_lock

    @classmethod
    def _strip_pending_section(cls, text: str) -> str:
        """proactive 路径专用：只去掉含 '你可能该回应' 的那一段。
        memory_block 用 【...】 作段落标题，按 【 分段处理。"""
        if "你可能该回应" not in text:
            return text
        parts = re.split(r"(?m)^(?=【)", text)
        kept = [p for p in parts if "你可能该回应" not in p]
        return "".join(kept).strip()

    @classmethod
    def _build_identity_prefix(
        cls,
        session_id: str,
        user_id: str,
        user_name: str,
        reply_target: str = "user",
        reply_target_name: str = "",
    ) -> str:
        now = datetime.now()
        weekday = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"][now.weekday()]
        time_str = now.strftime(f"%Y-%m-%d %H:%M，{weekday}")

        # 说话人：ai_self 时是「渊鸢（你自己）」，否则是用户名字
        if user_id == "ai_self":
            speaker_text = "渊鸢（你自己）"
        else:
            speaker_text = user_name

        # 对话对象
        if reply_target == "all":
            target_text = "ALL（房间里的所有人，公开广播）"
            single_chat = False
        else:
            target_name = reply_target_name or user_name
            target_text = f"{target_name}（单独对话）"
            single_chat = True

        try:
            all_users = user_manager.list_users()
            known_names = [
                u["name"] for u in all_users
                if u.get("name") and u["user_id"] != user_id
            ]
        except Exception:
            known_names = []

        known_text = "、".join(known_names) if known_names else "（还没有认识其他人）"

        prefix = (
            f"\n\n【当前时间】{time_str}\n"
            f"如果对方问'现在几点'或'今天几号'，用这个时间回答。\n"
            f"\n【说话人】{speaker_text}\n"
            f"【你在对谁说】{target_text}\n"
        )
        if single_chat:
            target_name = reply_target_name or user_name
            prefix += f"如果对方问'我是谁'，直接回答「{target_name}」。\n"
        prefix += (
            f"\n【你已经认识的人】{known_text}\n"
            f"规则：如果对方提到一个不在这份名单里的名字，"
            f"**不要假装认识**，自然地追问一句「（那个名字）是谁呀？」。\n"
            f"如果对方回答了身份（比如'是我朋友'），你可以记住这条关系。\n"
        )
        return prefix

    @classmethod
    def _build_relation_hint(cls, session_id: str, user_id: str, user_message: str) -> str:
        """两个触发场景：
        1. 有人对当前用户声称过关系，但当前用户还没确认（双向确认，优先）
        2. 用户提到 X 但关系未知（C 方案）
        """
        # social 路径 speaker 是 ai_self，不查关系（避免往 _relation_asked["social"] 写脏数据）
        if user_id == "ai_self":
            return ""
        asked = cls._relation_asked.setdefault(user_id, set())   # user_id 维度，跨连接持久

        # 场景 1：双向确认
        conn = database.get_conn()
        pending_claims = conn.execute(
            "SELECT c.claimant_id, u.name FROM relation_claims c "
            "JOIN users u ON c.claimant_id = u.user_id "
            "WHERE c.target_id = ? AND c.source = 'user_stated' "
            "AND NOT EXISTS ("
            "  SELECT 1 FROM relation_claims c2 "
            "  WHERE c2.claimant_id = c.target_id AND c2.target_id = c.claimant_id "
            "  AND c2.source = 'user_stated'"
            ")",
            (user_id,),
        ).fetchall()

        for pc in pending_claims:
            name = pc["name"]
            if name in asked:
                continue
            asked.add(name)
            return (
                f"\n【关系确认】\n"
                f"「{name}」之前提到过和你有关系，但你还没确认。\n"
                f"如果对话中有合适的时机，自然地问一句：「对了，你和{name}是什么关系呀？」\n"
                f"只问这一次，不要强行插入。\n"
            )

        # 场景 2：用户提到 X 但关系未知
        users = conn.execute(
            "SELECT user_id, name FROM users WHERE user_id != ? AND user_id != 'ai_self' AND name != ''",
            (user_id,),
        ).fetchall()

        for u in users:
            name = u["name"]
            if name not in user_message or name in asked:
                continue
            rel = database.get_user_user_relationship(user_id, u["user_id"])
            if rel and rel["confidence"] >= 0.5:
                continue
            asked.add(name)
            return (
                f"\n【关系确认】\n"
                f"用户提到了「{name}」，但你不知道他们是什么关系。\n"
                f"请在回复末尾自然地顺带问一句：「对了，你和{name}是什么关系呀？」\n"
                f"只问这一次，以后不用再问。\n"
            )
        return ""

    @classmethod
    def _try_resolve_pending(cls, session_id: str, user_id: str, user_message: str, target_name: str) -> None:
        """用户回答「朋友」「同事」这类简短词时，补上主语。"""
        relation_kws = {
            "好朋友": "friend", "朋友": "friend", "好友": "friend", "闺蜜": "friend",
            "同事": "colleague", "同学": "colleague", "老板": "colleague",
            "家人": "family", "妈妈": "family", "爸爸": "family",
            "男朋友": "partner", "女朋友": "partner", "恋人": "partner",
            "对象": "partner", "老公": "partner", "老婆": "partner",
            "对手": "rival", "敌人": "rival",
        }
        # 否定词优先
        if any(n in user_message for n in ("不是", "不算是", "没有", "不算")):
            for kw in relation_kws:
                if kw in user_message:
                    cls._relation_pending.pop(user_id, None)
                    print(f"[Chat] ⏭️ 用户否定关系: {target_name}", flush=True)
                    return

        for kw, rtype in relation_kws.items():
            if kw in user_message:
                relationship.update_from_relation_info(user_id, {
                    "target_name": target_name,
                    "relation_type": rtype,
                    "confidence": 0.85,
                    "evidence": user_message,
                })
                cls._relation_pending.pop(user_id, None)
                print(f"[Chat] ✅ 关系确认: → {target_name} ({rtype})", flush=True)
                return

        # 用户没回答关系，清 pending（不追问）
        cls._relation_pending.pop(user_id, None)

    @classmethod
    def _post_turn_tasks(
        cls, session_id: str, user_id: str, user_name: str,
        user_message: str, reply: str, message_id: str = "",
        addressed_to: str = "to_ai", target_user_id: str = "",
        is_proactive: bool = False,
    ) -> None:
        """对话结束后的统一收尾"""
        # 1-3 段保持原样 ...
        pending = cls._relation_pending.get(user_id)   # user_id 维度
        if pending:
            cls._try_resolve_pending(session_id, user_id, user_message, pending)

        m = re.search(r"你和([^\s，。,.!！?？]{1,20})是什么关系", reply)
        if m:
            target = m.group(1).strip()
            cls._relation_pending[user_id] = target   # user_id 维度
            print(f"[Chat] 🤔 AI 询问关系: {target}（等待用户回答）", flush=True)

        if user_id != "ai_self":
            try:
                relationship.update_after_turn(user_id, user_message, reply)
            except Exception as e:
                print(f"[Chat] ⚠️ 关系更新失败: {e}", flush=True)
            try:
                relationship.try_auto_detect_relation(user_id, user_message)
            except Exception as e:
                print(f"[Chat] ⚠️ 关系识别失败: {e}", flush=True)

        # 4. 异步 extract：proactive 路径跳过（触发源的 extract 已在 main.py no_reply 里跑过）
        if not is_proactive:
            print(f"[Chat] 🔍 调度 extract: msg={user_message[:30]!r} reply={reply[:20]!r}", flush=True)
            asyncio.create_task(
                extractor.extract_and_store(
                    cls._tool_provider, user_id, user_message, reply,
                    message_id=message_id,
                    addressed_to=addressed_to,
                    target_user_id=target_user_id,
                )
            )

    @classmethod
    async def _run_tool_tasks(cls, user_id, user_name, user_message, reply):
        """结构化任务串行跑：反思在前，提取在后，中间让出 1 秒"""
        try:
            await extractor.reflect_on_self(
                cls._tool_provider, user_id, user_name, user_message, reply
            )
        except Exception as e:
            print(f"[Chat] ⚠️ 被动反思失败: {e}", flush=True)

        await asyncio.sleep(1.0)   # 给 API 喘息，避免 RPM 撞墙

        try:
            await extractor.extract_and_store(
                cls._tool_provider, user_id, user_message, reply
            )
        except Exception as e:
            print(f"[Chat] ⚠️ 记忆提取失败: {e}", flush=True)

    # ========== 非流式对话（保留兼容） ==========

    @classmethod
    async def chat(cls, user_message: str, session_id: str = "") -> tuple:
        if not session_id:
            session_id = str(uuid.uuid4())
        message_id = str(uuid.uuid4())

        if cls._chat_provider is None:
            return "抱歉，我的大脑暂时离线了...", "难过", session_id

        user_id = await user_manager.identify_user(session_id=session_id)
        user = user_manager.get_current_user(user_id)
        user_name = user.get("name") or "对方"

        conv = cls._get_or_create_conv(session_id, user_id)

        identity_prefix = cls._build_identity_prefix(session_id, user_id, user_name)
        original_prompt = conv.system_prompt
        conv.system_prompt = original_prompt + identity_prefix
        conv.add("user", user_message)

        try:
            raw_reply = await cls._chat_provider.chat(conv.get_messages())
        except Exception as e:
            print(f"[Chat] ❌ Provider 调用失败: {e}", flush=True)
            conv.system_prompt = original_prompt
            return "思绪有些混乱...能再说一遍吗？", "疑惑", session_id
        finally:
            conv.system_prompt = original_prompt

        parser = ActionParser()
        clean, _ = parser.feed(raw_reply)
        tail, _ = parser.flush()
        clean += tail

        reply = clean.strip()
        emotion = parser.emotion or "冷静"
        conv.add("assistant", reply)

        cls._post_turn_tasks(session_id, user_id, user_name, user_message, reply, message_id=message_id)

        return reply, emotion, session_id

    # ========== 流式对话（核心） ==========

    @classmethod
    async def chat_stream(
        cls, user_message: str, session_id: str = "", message_id: str = "",
        addressed_to: str = "to_ai", target_user_id: str = "", sem_cache: dict | None = None,
        room_id: str = "room_default",
        proactive_conv_id: int | None = None,
        proactive_speaker: dict | None = None,
        caller_holds_lock: bool = False,
        reminder_memory_id: str | None = None,
        skip_memory: bool = False,
        reminder_owner_name: str = "",
        proactive_note: str = "",
        reply_target: str = "user", 
        reply_target_name: str = "",
    ):
        if not session_id:
            session_id = str(uuid.uuid4())
        if not message_id:
            message_id = str(uuid.uuid4())

        is_reminder = reminder_memory_id is not None
        is_proactive = (
            proactive_conv_id is not None
            or reminder_memory_id is not None
            or bool(proactive_note)
        )

        if cls._chat_provider is None:
            text = "抱歉，我的大脑暂时离线了..."
            yield {"type": "chunk", "text": text}
            yield {"type": "final", "text": text, "emotion": "难过",
                   "session_id": session_id, "actions": []}
            return

        # ===== 全局锁：AI 唯一 =====
        lock = cls._get_global_lock()
        lock_acquired = False
        if not caller_holds_lock:
            await lock.acquire()
            lock_acquired = True

        try:
            # ===== 对话对象识别 =====
            if is_proactive and proactive_speaker:
                user_id = proactive_speaker["user_id"]
                user_name = proactive_speaker["user_name"]
                session_id = proactive_speaker["session_id"]
            else:
                user_id = await user_manager.identify_user(session_id=session_id)
                user = user_manager.get_current_user(user_id)
                user_name = user.get("name") or "对方"

            conv = cls._get_or_create_conv(session_id, user_id, room_id=room_id)

            if user_id != "ai_self":
                try:
                    database.touch_member(room_id, user_id)
                except Exception as e:
                    print(f"[Chat] ⚠️ 心跳更新失败: {e}", flush=True)

            # ---- 记忆检索 ----
            memory_block = ""
            if not skip_memory:
                try:
                    raw = await asyncio.to_thread(
                        retriever.build_memory_block, user_message, user_id, user_name, session_id,
                        sem_cache=sem_cache,
                    )
                    if isinstance(raw, str):
                        memory_block = raw
                        if is_proactive:
                            memory_block = cls._strip_pending_section(memory_block)
                    elif raw is not None:
                        print(f"[Chat] ⚠️ build_memory_block 返回非 str: {type(raw).__name__}", flush=True)
                except Exception as e:
                    import traceback
                    print(f"[Chat] ⚠️ 记忆检索失败（继续对话）: {e}", flush=True)
                    traceback.print_exc()
                

            # social 对房间：speaker=ai_self + addressed_name 空 → 只时间
            # 定向 social：addressed_name="夏凛" → 完整 prompt，对话对象=夏凛
            identity_prefix = cls._build_identity_prefix(
                session_id, user_id, user_name,
                reply_target=reply_target,
                reply_target_name=reply_target_name,
            ) or ""
            relation_hint = cls._build_relation_hint(session_id, user_id, user_message)

            original_prompt = conv.system_prompt or ""
            conv.system_prompt = original_prompt + identity_prefix + relation_hint + memory_block

            if memory_block:
                print(f"[Chat] 🧠 注入记忆 {memory_block.count('- ')} 条，{len(memory_block)} 字", flush=True)
                print(f"[Chat] 📄 memory_block:\n{memory_block}", flush=True)
            else:
                print("[Chat] 🧠 注入记忆 0 条", flush=True)

            # 诊断：proactive 路径打印 identity_prefix（确认【说话人】/【你在对谁说】生效）
            if identity_prefix:
                print(f"[Chat] 📄 identity_prefix:\n{identity_prefix}", flush=True)

            _ut = sem_cache.get("utterance_type", {}) if sem_cache else {}
            _ut_top = max(_ut, key=_ut.get) if _ut else ""

            # proactive 统一用临时 messages 拼 note，不进 conv.history
            if is_reminder:
                # reminder：保留 owner_name 兜底（旧调用兼容），scheduler 新调用可直接传 proactive_note
                if proactive_note:
                    note_text = proactive_note
                elif reminder_owner_name and reminder_owner_name != user_name:
                    note_text = (
                        f"（你注意到有一件待办到点了：{user_message}。"
                        f"这条是 {reminder_owner_name} 托你提醒 {user_name} 的。"
                        f"自然提醒一下 {user_name}，可以提一句是 {reminder_owner_name} 让你提醒的。）"
                    )
                else:
                    note_text = f"（你注意到有一件待办到点了：{user_message}。自然提醒一下 {user_name}。）"
                llm_messages = conv.get_messages() + [{"role": "user", "content": note_text}]
            elif proactive_conv_id is not None:
                # interject：兼容旧调用，可用 proactive_note 覆盖
                note_text = proactive_note or (
                    f"（你注意到 {user_name} 刚才在房间里说：{user_message}，想自然地插一句。）"
                )
                llm_messages = conv.get_messages() + [{"role": "user", "content": note_text}]
            elif proactive_note:
                # social（或其他 proactive）：直接用传入的 note
                llm_messages = conv.get_messages() + [{"role": "user", "content": proactive_note}]
            else:
                conv.add(
                    "user", user_message,
                    is_addressed_to_ai=(1 if addressed_to == "to_ai" else 0),
                    utterance_type=_ut_top,
                )
                llm_messages = conv.get_messages()

            parser = ActionParser()
            collected_actions: list[str] = []
            full_clean = ""

            try:
                async for chunk in cls._chat_provider.chat_stream(llm_messages, max_tokens=800):
                    clean, acts = parser.feed(chunk)
                    for a in acts:
                        tag = map_action_to_live2d(a)
                        if tag and tag not in collected_actions:
                            collected_actions.append(tag)
                    if clean:
                        full_clean += clean
                        yield {"type": "chunk", "text": clean}
            except Exception as e:
                print(f"[Chat] ❌ Stream 失败: {e}", flush=True)
                yield {"type": "final", "text": "思绪有些混乱...", "emotion": "疑惑",
                       "session_id": session_id, "actions": []}
                return
            finally:
                conv.system_prompt = original_prompt

            tail, tail_acts = parser.flush()
            for a in tail_acts:
                tag = map_action_to_live2d(a)
                if tag and tag not in collected_actions:
                    collected_actions.append(tag)
            if tail:
                full_clean += tail
                yield {"type": "chunk", "text": tail}

            reply = full_clean.strip()
            emotion = parser.emotion or "冷静"
            conv.add("assistant", reply, persist=not is_proactive)


            # ---- 标记 pending ----
            if proactive_conv_id is not None:
                # 插话：精确标记触发源
                try:
                    n = database.mark_conv_responded(proactive_conv_id)
                    if n:
                        print(f"[Chat] ✅ 插话标记已回应: conv={proactive_conv_id}", flush=True)
                except Exception as e:
                    print(f"[Chat] ⚠️ 插话标记失败: {e}", flush=True)
            elif is_reminder:
                # 提醒：不在这里标记，由 reminders.py 推送成功后 mark_reminder_sent
                pass
            elif is_proactive:
                # social：无标记
                pass
            elif addressed_to == "to_ai" and reply.strip() and "你可能该回应" in memory_block:
                # to_ai 兜底路径：保持粗标记（等 retriever 改造后再精确化）
                try:
                    n = database.mark_pending_responded(room_id)
                    if n:
                        print(f"[Chat] ✅ 标记已回应: {n} 条", flush=True)
                except Exception as e:
                    print(f"[Chat] ⚠️ 标记已回应失败: {e}", flush=True)
            else:
                try:
                    from room.compressor import maybe_trigger_compress
                    asyncio.create_task(
                        maybe_trigger_compress(cls._tool_provider, room_id)
                    )
                except Exception as e:
                    print(f"[Chat] ⚠️ 压缩触发失败: {e}", flush=True)                

            cls._post_turn_tasks(
                session_id, user_id, user_name, user_message, reply,
                message_id=message_id,
                addressed_to=addressed_to,
                target_user_id=target_user_id,
                is_proactive=is_proactive,
            )

            yield {
                "type": "final",
                "text": reply,
                "emotion": emotion,
                "session_id": session_id,
                "actions": collected_actions,
            }
        finally:
            if lock_acquired:
                lock.release()

    @classmethod
    async def _maybe_self_review(cls, session_id: str, user_id: str, user_name: str):
        """断开时检查：本次会话 >= 6 轮，触发主动回看"""
        conv_key = f"ai:{user_id}"
        conv = cls.conversations.get(conv_key)
        if not conv or len(conv.history) < 12:
            return

        try:
            await extractor.self_review(
                cls._tool_provider, user_id, user_name, conv.history[-12:]
            )
        except Exception as e:
            print(f"[Chat] ⚠️ 主动回看失败: {e}", flush=True)

    # ========== 工具方法 ==========

    @classmethod
    def clear_session(cls, session_id: str) -> None:
        """session 级清理：只清旧版按 session_id 存的关系状态（兼容）。
        ConversationStore 改为跨连接持久（key=ai:{user_id}），不再按 session_id 清。
        关系状态改用 user_id 维度（见 _relation_asked/_pending），session 级不再有残留。"""
        n = 0
        for k in list(cls._relation_asked.keys()):
            if k == session_id:
                del cls._relation_asked[k]
                n += 1
        for k in list(cls._relation_pending.keys()):
            if k == session_id:
                del cls._relation_pending[k]
                n += 1
        if n:
            print(f"[Chat] 🗑️ 清理 session 级残留: {session_id[:8]}... ({n} 条)", flush=True)
import os
import sys
import json
import asyncio
import base64
import uuid
from pathlib import Path
from contextlib import asynccontextmanager

# 加载环境变量
from dotenv import load_dotenv
load_dotenv(Path(__file__).parent / ".env")

# ========== 配置 ==========
PORT = int(os.getenv("PYTHON_PORT", "8000"))
HOST = os.getenv("PYTHON_HOST", "127.0.0.1")

# TTS 模式: http / websocket / bidi (双向流式，支持 phoneme 时间戳)
USE_OLLAMA = os.getenv("USE_OLLAMA", "false").lower() == "true"
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:7b")
DEEPSEEK_KEY = os.getenv("DEEPSEEK_API_KEY", "")

# ========== 日志 ==========
def log(msg: str):
    print(msg, flush=True)

# ========== 服务导入 ==========
from tts import TTSService, TTS_MODE, TTSWebSocketService, TTSBidirectionalService, TTSResult
from core.chat_service import ChatService
from core.sentence_buffer import SentenceBuffer
from core.constants import EMOTION_MAP
from proactive.connections import registry
from proactive.interject import maybe_interject
from memory import user_manager
from feedback.manager import save_feedback, save_auto_candidate, get_feedback_stats, cache_pending, pop_pending
from llm import OllamaProvider, DeepSeekProvider


# 每个房间的上一句路由结果，用于回答继承
last_route_by_room: dict[str, dict] = {}


# ========== FastAPI 应用 ==========
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

@asynccontextmanager
async def lifespan(app: FastAPI):
    # ===== startup =====

    # 1. 记忆生命周期任务
    if ChatService._tool_provider is None:
        log("[Memory] ⚠️ LLM Provider 未配置，生命周期任务跳过")
    else:
        from memory.lifecycle import lifecycle_loop
        asyncio.create_task(lifecycle_loop(ChatService._tool_provider, interval_hours=6.0))
        log("[Memory] 🧹 生命周期任务已启动（每 6 小时）")

        from room.compressor import compress_loop
        asyncio.create_task(compress_loop(ChatService._tool_provider, interval_minutes=10))
        log("[Compressor] 📦 房间压缩任务已启动（每 10 分钟，10 分钟前 / 未压缩 ≥10 条触发）")

    # 2. ChromaDB 异步预热
    async def _warmup():
        try:
            from memory import vector_store
            for name in ("user_memories", "ai_reflections", "ai_behaviors", "workspace_items"):
                await asyncio.to_thread(vector_store._get_collection, name)
            log("[Memory] ✅ ChromaDB 预热完成（4 个 collection）")
        except Exception as e:
            log(f"[Memory] ⚠️ ChromaDB 预热失败（首次聊天时会懒加载）: {e}")

        try:
            from core.semantic_judge import judge_injection
            await asyncio.to_thread(judge_injection, "预热")
            log("[Semantic] ✅ Ruhui 预热完成")
        except Exception as e:
            log(f"[Semantic] ⚠️ Ruhui 预热失败（首次聊天时会懒加载）: {e}")

    asyncio.create_task(_warmup())

    # 3. 任务型主动（每分钟扫到期提醒）
    if ChatService._tool_provider is None:
        log("[Proactive] ⚠️ LLM Provider 未配置，任务型主动跳过")
    else:
        from proactive.reminders import reminder_loop
        asyncio.create_task(reminder_loop(ChatService._tool_provider, registry))
        log("[Proactive] ⏰ 任务型主动已启动（每分钟扫一次到期提醒）")

        from proactive.social import social_loop
        asyncio.create_task(social_loop(ChatService._tool_provider, registry))
        log("[Proactive] 💬 社交型主动已启动（每 5 分钟扫一次环境）")

    yield  # ← 应用运行中

    # ===== shutdown =====
    # 目前没有需要清理的资源，留空


app = FastAPI(lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])

@app.get("/")
async def root():
    return {"status": "ok", "message": "Yvaine is running!"}

@app.get("/health")
async def health():
    return {"status": "healthy"}

@app.get("/test-tts")
async def test_tts():
    """测试 TTS 合成"""
    audio = await TTSService.synthesize("你好，我是 Yvaine")
    return {"status": "ok" if audio else "error", "length": len(audio) if audio else 0, "mode": TTS_MODE}

@app.get("/test-tts-emotion")
async def test_tts_emotion():
    """测试带情感的 TTS 合成"""
    results = {}
    for emotion in ["happy", "sad", "angry", "surprised"]:
        audio = await TTSService.synthesize("你好，我是 Yvaine，今天心情怎么样？", emotion=emotion)
        results[emotion] = {"status": "ok" if audio else "error", "length": len(audio) if audio else 0}
    return {"mode": TTS_MODE, "results": results}


@app.get("/feedback/stats")
async def feedback_stats():
    """反馈统计"""
    return get_feedback_stats()

@app.websocket("/ws/chat")
async def ws_chat(ws: WebSocket):
    await ws.accept()
    session_id = ws.query_params.get("session_id") or str(uuid.uuid4())
    current_user_id = "default" 
    current_user_name = "对方" 

    log(f"✨ WebSocket 连接建立 | 会话: {session_id[:8]}...")

    try:
        while True:
            data = await ws.receive_text()
            msg = json.loads(data)

            # ---------- 登录 ----------
            if msg.get("type") == "login":
                user_id = msg.get("userId", "default")
                user_manager.bind_session(session_id, user_id)
                user = user_manager.get_current_user(user_id)
                log(f"[Auth] 登录: {user.get('name')} ({user_id[:8]})")
                current_user_id = user_id
                current_user_name = user.get("name") or "对方"
                # 加入默认房间
                try:
                    from memory import database
                    is_new = database.join_room("room_default", user_id)
                    if is_new:
                        log(f"[Room] 🚪 {user.get('name')} 进入 room_default（未发言，暂不算活跃）")
                    else:
                        log(f"[Room] 🔄 {user.get('name')} 已在 room_default（状态保持，发言后才刷新活跃）")
                except Exception as e:
                    log(f"[Room] ⚠️ 加入房间失败: {e}")

                # ✅ 注册连接到 proactive 注册表（放这里）
                try:
                    await registry.register(
                        room_id="room_default",
                        ws=ws,
                        session_id=session_id,
                        user_id=user_id,
                        user_name=current_user_name,
                    )
                    log(f"[Proactive] 🔗 连接已注册 | {current_user_name} → room_default")
                except Exception as e:
                    log(f"[Proactive] ⚠️ 注册连接失败: {e}")

                await ws.send_json({
                    "type": "login_ack",
                    "userId": user_id,
                    "name": user.get("name", ""),
                    "roomId": "room_default",
                })
                continue

            # ---------- 获取用户列表 ----------
            if msg.get("type") == "list_users":
                await ws.send_json({
                    "type": "user_list",
                    "users": user_manager.list_users(),
                })
                continue



            # ---------- 新建用户 ----------
            if msg.get("type") == "create_user":
                name = msg.get("name", "").strip()
                if name:
                    user = user_manager.create_user(name)
                    log(f"[Auth] 新建用户: {name}")
                    await ws.send_json({"type": "user_created", **user})
                continue

            # ---------- 主动离开房间 ----------
            if msg.get("type") == "leave_room":
                try:
                    from memory import database
                    database.leave_room("room_default", current_user_id)
                    log(f"[Room] 🚪 {current_user_name} 离开 room_default")
                except Exception as e:
                    log(f"[Room] ⚠️ 离开房间失败: {e}")
                continue

            # ---------- 评分消息 ----------
            if msg.get("type") == "feedback":
                message_id = msg.get("messageId", "")
                rating = msg.get("rating", "")
                if message_id and rating in ("good", "bad"):
                    context = pop_pending(message_id)
                    if context:
                        ok = save_feedback(context, rating)
                        log(f"[Feedback] {'✅' if ok else '❌'} {rating}: {message_id[:8]}")
                        await ws.send_json({
                            "type": "feedback_ack",
                            "status": "ok" if ok else "save_failed",
                            "messageId": message_id,
                        })
                    else:
                        await ws.send_json({
                            "type": "feedback_ack",
                            "status": "not_found",
                            "messageId": message_id,
                        })
                continue

            # ---------- 聊天消息 ----------
            user_text = msg.get("text", "").strip()
            if not user_text:
                continue

            # 消息路由：判断对谁说
            from room.router import classify_message
            try:
                known_users = user_manager.list_users()
            except Exception:
                known_users = []
            sem_for_route = {}
            try:
                from core.semantic_judge import judge_injection
                sem_for_route = judge_injection(user_text)
            except Exception:
                pass
            last_route = last_route_by_room.get("room_default")
            # 算房间里其他活跃用户数（排除当前说话人和 AI）
            other_active_count = 1  # 保守默认
            try:
                from memory import database as _db
                active_members = _db.list_active_members("room_default", active_minutes=30)
                other_active_count = sum(
                    1 for m in active_members if m["user_id"] != current_user_id
                )
            except Exception as e:
                log(f"[Room] ⚠️ 计算活跃成员失败: {e}")

            route = classify_message(
                user_text, current_user_id, known_users,
                utterance_type=sem_for_route.get("utterance_type", {}),
                last_message=last_route,
                other_active_count=other_active_count,
            )
            log(f"[Room] 📍 路由: {route['addressed_to']} target={route['target_name']!r} "
                f"conf={route['confidence']:.2f} other_active={other_active_count}")
            # 存本次路由，供下一句继承
            last_route_by_room["room_default"] = {
                "speaker_id": current_user_id,
                "addressed_to": route["addressed_to"],
                "target_user_id": route["target_user_id"],
            }

            log(f"[User] {user_text}")
            message_id = str(uuid.uuid4())

            is_no_reply = route["addressed_to"] != "to_ai"

            # 每轮对话更新心跳
            try:
                from memory import database as _db
                _db.touch_member("room_default", current_user_id)
            except Exception as e:
                log(f"[Room] ⚠️ 心跳更新失败: {e}")

            conv_id = None
            if is_no_reply:
                try:
                    from memory import database
                    _ut = sem_for_route.get("utterance_type", {})
                    _ut_top = max(_ut, key=_ut.get) if _ut else ""
                    conv_id = database.append_conversation(
                        session_id, current_user_id, "user", user_text,
                        room_id="room_default",
                        is_addressed_to_ai=0,
                        utterance_type=_ut_top,
                    )
                except Exception as e:
                    log(f"[Room] ⚠️ 写入房间历史失败: {e}")

                try:
                    from room.compressor import maybe_trigger_compress
                    asyncio.create_task(maybe_trigger_compress(ChatService._tool_provider, "room_default"))
                except Exception as e:
                    log(f"[Compressor] ⚠️ 触发检查失败: {e}")

                # 异步 extract：to_user / to_all / unknown 也要提取记忆
                if ChatService._tool_provider is not None:
                    try:
                        from memory import extractor
                        asyncio.create_task(
                            extractor.extract_and_store(
                                ChatService._tool_provider,
                                current_user_id,
                                user_text,
                                ai_reply="",
                                message_id=message_id,
                                addressed_to=route["addressed_to"],
                                target_user_id=route["target_user_id"],
                            )
                        )
                    except Exception as e:
                        log(f"[Room] ⚠️ extract 调度失败: {e}")

                # 异步打标 → 如果 should=1 且房间有活跃连接，触发当场插话
                if conv_id and ChatService._tool_provider is not None:
                    try:
                        from room.watcher import mark_should_respond

                        async def _watch_and_interject():
                            should = await mark_should_respond(
                                ChatService._tool_provider,
                                conv_id=conv_id,
                                speaker_name=current_user_name,
                                message=user_text,
                                room_id="room_default",
                            )
                            if should == 1:
                                await maybe_interject("room_default", conv_id, registry)

                        asyncio.create_task(_watch_and_interject())
                    except Exception as e:
                        log(f"[Watcher] ⚠️ 打标调度失败: {e}")

                await ws.send_json({
                    "type": "message",
                    "text": "",
                    "emotion": "冷静",
                    "actions": [],
                    "sessionId": session_id,
                    "messageId": message_id,
                })
                continue

            # ===== to_ai：正常走 chat_stream =====

            # 流式接收 + 句子切分（to_ai 和 to_user 共用同一条链路，区别只在 no_reply）
            sentence_buf = SentenceBuffer()
            sentences: list[str] = []
            emotion = "冷静"
            actions: list[str] = []

            async for event in ChatService.chat_stream(
                user_text, session_id, message_id=message_id,
                addressed_to=route["addressed_to"],
                target_user_id=route["target_user_id"],
                sem_cache=sem_for_route,
                room_id="room_default",
            ):
                if event["type"] == "chunk":
                    sentences.extend(sentence_buf.feed(event["text"]))
                elif event["type"] == "final":
                    emotion = event["emotion"]
                    actions = event.get("actions", [])
                    tail = sentence_buf.flush()
                    if tail:
                        sentences.append(tail)

            full_reply = "".join(sentences) if sentences else ""
            log(f"[渊鸢] {full_reply[:50]}... | 情绪: {emotion}")
            # AI 回复后，把上一条路由标为"AI 刚说过话"，供下一句追问继承
            if full_reply.strip():
                last_route_by_room["room_default"] = {
                    "speaker_id": "ai_self",
                    "addressed_to": "to_ai",
                    "target_user_id": current_user_id,
                }

            # 情绪映射
            tts_emotion = EMOTION_MAP.get(emotion, "")

            # 只有 to_ai 且有实际回复，才进 feedback 和 pending_feedback
            if not is_no_reply and full_reply.strip():
                feedback_context = {
                    "message_id": message_id,
                    "session_id": session_id,
                    "user_id": current_user_id,
                    "user_message": user_text,
                    "ai_reply": full_reply,
                    "emotion": emotion,
                    "tts_emotion": tts_emotion,
                }
                cache_pending(message_id, feedback_context)
                save_auto_candidate(feedback_context)


            # 发送完整文本（to_user 时 full_reply 为空，前端不渲染气泡，只重置 isTyping）
            await ws.send_json({
                "type": "message",
                "text": full_reply,
                "emotion": emotion,
                "actions": actions,
                "sessionId": session_id,
                "messageId": message_id,
            })


            # 逐句合成 TTS 并按顺序发送
            total = len(sentences)
            for idx, sentence in enumerate(sentences):
                tts_result = await TTSService.synthesize_with_phonemes(
                    sentence, emotion=tts_emotion
                )
                if tts_result.audio_base64:
                    await ws.send_json({
                        "type": "audio",
                        "audioBase64": tts_result.audio_base64,
                        "phonemes": [p.to_dict() for p in tts_result.phonemes] if tts_result.phonemes else None,
                        "words": [w.to_dict() for w in tts_result.words] if tts_result.words else None,
                        "durationMs": tts_result.duration_ms,
                        "sequenceIndex": idx,
                        "isLastChunk": idx == total - 1,
                    })
                    log(f"🎵 句子 {idx+1}/{total} 音频已发送 ({len(sentence)} 字)")
                else:
                    log(f"⚠️ 句子 {idx+1}/{total} TTS 失败")

    except WebSocketDisconnect:
        log(f"💫 WebSocket 断开 | 会话: {session_id[:8]}...")
        try:
            await registry.unregister(ws)
        except Exception as e:
            log(f"[Proactive] ⚠️ 注销连接失败: {e}")
        try:
            await ChatService._maybe_self_review(
                session_id, current_user_id, current_user_name
            )
        except Exception as e:
            log(f"⚠️ 主动回看失败: {e}")
        user_manager.unbind_session(session_id)
        ChatService.clear_session(session_id)
    except Exception as e:
        log(f"❌ WebSocket 错误: {e}")
        try:
            await registry.unregister(ws)
        except Exception:
            pass
        user_manager.unbind_session(session_id)
        ChatService.clear_session(session_id)


# ========== 启动 ==========
if __name__ == "__main__":
    try:
        import uvicorn

        # 1. 初始化 TTS
        asyncio.run(TTSService.initialize())

        # 2. 选择并配置 LLM Provider
        if USE_OLLAMA:
            _provider = OllamaProvider(model=OLLAMA_MODEL)
        elif DEEPSEEK_KEY:
            _provider = DeepSeekProvider(api_key=DEEPSEEK_KEY)
        else:
            _provider = None
            log("⚠️ 未配置任何 LLM（USE_OLLAMA=false 且 DEEPSEEK_API_KEY 为空）")

        # 3. 加载人格设定
        _personality_path = Path(__file__).parent / "personality" / "system_prompt.txt"
        try:
            _system_prompt = _personality_path.read_text(encoding="utf-8")
            log(f"[Chat] ✅ 已加载人格设定: {_personality_path}")
        except Exception as e:
            log(f"[Chat] ⚠️ 人格设定加载失败: {e}")
            _system_prompt = "你是渊鸢（Yvaine Astra），一个理性而温柔的 AI 旅伴。回复末尾用 [情绪:冷静] 标注情绪。"

        # 4. 注入 ChatService
        ChatService.configure(provider=_provider, system_prompt=_system_prompt)


        log(f"🚀 启动 Yvaine 后端服务 {HOST}:{PORT}")
        log(f"   环境变量 PYTHON_PORT={os.getenv('PYTHON_PORT', '未设置')}")
        log(f"   工作目录: {os.getcwd()}")
        log(f"   TTS 模式: {TTS_MODE}")
        uvicorn.run(app, host=HOST, port=PORT, reload=False)

    except KeyboardInterrupt:
        log("\n👋 收到退出信号，正在清理...")
        if TTS_MODE == "bidi":
            asyncio.run(TTSBidirectionalService.close())
        elif TTS_MODE == "websocket":
            asyncio.run(TTSWebSocketService.close())
        sys.exit(0)
    except Exception as e:
        sys.stderr.write(f"启动失败: {e}\n")
        sys.stderr.write(f"类型: {type(e).__name__}\n")
        import traceback
        traceback.print_exc()
        sys.exit(1)
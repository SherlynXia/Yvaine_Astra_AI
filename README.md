# Yvaine Astra AI（渊鸢）

一个基于 **Tauri + Vue + TypeScript** 的 Live2D AI 虚拟伴侣桌面应用，集成 **Python FastAPI** 后端，支持流式对话、语音合成、长期记忆、动作/对白分离与 Live2D 口型同步。

---

## 技术栈

| 层级 | 技术 |
|------|------|
| 桌面框架 | Tauri 2.x (Rust) |
| 前端框架 | Vue 3 + TypeScript + Vite |
| 图形渲染 | PixiJS 6 + pixi-live2d-display (Cubism 4) |
| 后端框架 | Python FastAPI + Uvicorn |
| LLM 对话 | DeepSeek API（默认 `deepseek-flash`）/ 本地 Ollama，流式输出 |
| TTS 语音 | 火山引擎豆包语音合成 2.0（双向流式 + phoneme） |
| 记忆系统 | SQLite 十五表 + ChromaDB 四 collection（bge-small-zh-v1.5 本地加载） |
| 语义判断 | Ruhui 0.8B LLM 后端（本地加载），输出工作/关系/指令三类概率 + `utterance_type` 五类（陈述/偏好/指令/指代旧话题/闲聊） |

---

## 项目结构

```
Yvaine_Astra_AI/
├── backend/
│   ├── main.py                     # FastAPI 入口（已瘦身）
│   ├── requirements.txt
│   ├── .env / .env.example
│   ├── core/
│   │   ├── chat_service.py         # 编排层：记忆 + LLM + 情绪 + 动作
│   │   ├── action_parser.py        # 流式剥离 () 中的动作描写
│   │   ├── semantic_judge.py       # Ruhui 语义判断（工作/关系/指令概率）
│   │   ├── sentence_buffer.py      # 流式句子切分（main 和 proactive 共用）
│   │   └── constants.py            # EMOTION_MAP 等共享常量
│   ├── proactive/                  # 💬 主动对话层（三子任务全完成）
│   │   ├── __init__.py
│   │   ├── connections.py          # 房间连接注册表（room_id → [WebSocket]）
│   │   ├── scheduler.py            # 统一调度：锁/冷却/chat_stream/推送/反馈/TTS
│   │   ├── interject.py            # 当场插话（触发判断 → scheduler）
│   │   ├── reminders.py            # 任务型主动（expires_at 到期 → scheduler）
│   │   └── social.py               # 社交型主动（环境判断 → scheduler）
│   ├── room/                       # 🏠 房间层
│   │   ├── router.py               # 消息路由：to_ai / to_user / to_all / unknown
│   │   ├── watcher.py              # 观察：对非 to_ai 消息打标 should_ai_respond
│   │   └── compressor.py           # 房间对话压缩（30 分钟前 / 超量触发）
│   ├── llm/                        # 🤖 LLM 层
│   │   ├── base.py                 # LLMProvider 接口（含 chat_stream）
│   │   ├── ollama_provider.py
│   │   └── deepseek_provider.py
│   ├── tts/                        # 🔊 TTS 层
│   │   ├── facade.py               # TTSService 门面
│   │   ├── http.py                 # HTTP V3
│   │   ├── websocket.py            # WS 单向流式
│   │   └── bidi.py                 # 双向流式（phoneme）
│   ├── memory/                     # 🧬 记忆层
│   │   ├── database/               # SQLite 存储层（拆包：8 子模块 + __init__.py re-export）
│   │   │   ├── __init__.py         # re-export 所有（`from memory import database` 不变）
│   │   │   ├── _core.py            # get_conn / _now / _init_tables / DB_PATH / _conn
│   │   │   ├── users.py            # users 表
│   │   │   ├── memories.py         # user_memories + ai_reflections + ai_behaviors
│   │   │   ├── rooms.py            # rooms + room_members + summaries + 提醒
│   │   │   ├── conversations.py    # conversation_history
│   │   │   ├── feedback.py         # feedback + llm_traces
│   │   │   ├── workspace.py        # workspace_topics + workspace_items
│   │   │   └── relationships.py    # 关系网三张表 + 观察
│   │   ├── short_term.py           # ConversationStore（history 跨连接持久，key=ai:{user_id}；summaries 已废弃）
│   │   ├── summarizer.py           # 已废弃：压缩由 room.compressor 接管
│   │   ├── vector_store.py         # ChromaDB 四 collection
│   │   ├── extractor.py            # 事实提取 + memory_layer 分流 + 关系抽取
│   │   ├── reflection.py           # 用户规律反思（含衰减/强化）
│   │   ├── retriever.py            # 六段按需检索：核心事实/相关/理解/经验/工作话题/关系
│   │   ├── injection_controller.py # 注入控制器：纯规则，消费语义信号 + 人名，决定注入哪些段
│   │   ├── name_match.py           # 名字匹配：长名字优先占位，短名字跳过重叠区间
│   │   ├── time_parser.py          # 中文时间表达 → 绝对日期
│   │   ├── lifecycle.py            # TTL + 衰减 + 话题归档 + 反思调度
│   │   ├── workspace.py            # 工作记忆：话题匹配 + 素材写入 + 归档
│   │   ├── relationship.py         # 关系网：AI↔用户三维 + 用户↔用户融合 + 隐私梯度
│   │   └── user_manager.py         # 用户管理 + 声纹接口预留
│   ├── feedback/
│   │   ├── manager.py              # 手动反馈 + 自动熵筛选入口
│   │   └── entropy.py              # 对话价值熵计算与分级筛网
│   ├── personality/
│   │   └── system_prompt.txt
│   ├── data/
│   │   ├── feedback.jsonl
│   │   ├── memory.db               # SQLite（不提交）
│   │   ├── chroma/                 # 向量库（不提交）
│   │   ├── conversations/
│   │   ├── memories/
│   │   └── .gitkeep
│   ├── memory_cli.py               # 记忆管理 CLI
│   ├── models/
│   │   └── bge-small-zh/           # 本地嵌入模型（不提交 Git）
│   └── training/
│       └── README.md
├── src/                            # Vue 前端
│   ├── main.ts                     # 应用入口
│   ├── App.vue                     # 根组件
│   ├── assets/
│   │   └── vue.svg
│   ├── components/
│   │   ├── Live2DCanvas.vue        # Live2D 主画布组件
│   │   ├── ChatPanel.vue           # 聊天面板组件
│   │   ├── ExpressionPanel.vue     # 表情控制面板组件
│   │   └── MotionPanel.vue         # 动作控制面板组件
│   ├── composables/
│   │   ├── useChat.ts              # 聊天逻辑组合式函数
│   │   ├── useLive2D.ts            # Live2D 模型控制组合式函数
│   │   └── useWebSocket.ts         # WebSocket 连接组合式函数
│   └── constants/
│       └── live2d.ts               # 表情/动作常量配置
├── src-tauri/                      # Tauri Rust 后端
├── index.html                      # HTML 入口
├── package.json                    # 前端依赖
├── vite.config.ts
└── tsconfig.json
```

---

## 前端模块说明

### 1. 入口文件

#### `main.ts` — 应用入口
创建 Vue 应用实例并挂载到 `#app`。

#### `App.vue` — 根组件
引入 `Live2DCanvas` 组件，设置全局样式（全屏无边距）。

---

### 2. 组件 (Components)

#### `Live2DCanvas.vue` — Live2D 主画布
核心容器组件，整合 Live2D 模型渲染、聊天、表情控制、动作控制。职责：
- 初始化 Live2D 模型 (`useLive2D`)
- 建立聊天功能 (`useChat`)，连接到 Python 后端
- 渲染 `ExpressionPanel`、`MotionPanel`、`ChatPanel` 子组件
- 管理窗口 resize 事件
- 鼠标跟随开关（右上角 `👁️` / `🚫`）
- 接收 `actions` 并映射为模型参数变化

#### `ChatPanel.vue` — 聊天面板
聊天 UI 组件，提供：
- 展开/收起切换
- 连接状态指示
- 消息列表（用户/AI 气泡）
- 文本输入与发送
- 用户下拉框 + 新建用户按钮（`＋`）
- 每条 AI 消息下方 👍/👎 评分按钮

| Props | 类型 | 说明 |
|-------|------|------|
| `history` | `ChatHistoryItem[]` | 对话历史记录 |
| `isConnected` | `boolean` | WebSocket 连接状态 |
| `isConnecting` | `boolean` | 是否正在连接 |
| `isTyping` | `boolean` | AI 是否正在生成回复 |
| `users` | `{ user_id: string; name: string }[]` | 用户列表 |
| `currentUser` | `{ user_id: string; name: string } \| null` | 当前登录用户 |

| Emits | 参数 | 说明 |
|-------|------|------|
| `send` | `text: string` | 发送用户消息 |
| `testTTS` | - | 触发 TTS 测试 |
| `feedback` | `messageId: string, rating: 'good' \| 'bad'` | 用户评分 |
| `switchUser` | `userId: string` | 切换用户 |
| `createUser` | `name: string` | 新建用户 |

#### `ExpressionPanel.vue` — 表情控制面板
Live2D 表情参数切换面板，分类控制：

| 分类 | Props | 说明 |
|------|-------|------|
| 面部 | `currentFacial` | 脸红/脸黑/流泪/生气/惊讶/疑惑 |
| 眼睛 | `currentEyes` | 星星眼/爱心眼/金钱眼/白眼 |
| 嘴巴 | `currentMouth` | 歪嘴右/歪嘴左/舌头 |
| 发型 | `currentHair` | 马尾 |
| 饰品 | `currentAccessories` | 猫耳/翅膀/王冠/手柄/直播套装（多选） |

| Emits | 参数 | 说明 |
|-------|------|------|
| `set` | `category: string, id: string` | 设置某个分类的表情 |
| `clear` | - | 清除全部表情 |

#### `MotionPanel.vue` — 动作控制面板
Live2D 动作触发面板，提供：
- 待机动作 (`Idle`)
- 挥手动作 (`Tap`, index=0)
- 媚眼动作 (`Tap`, index=1)

| Emits | 参数 | 说明 |
|-------|------|------|
| `play` | `group: string, index?: number` | 播放指定动作组 |

---

### 3. 组合式函数 (Composables)

#### `useWebSocket.ts` — WebSocket 连接管理
管理与 Python 后端的 WebSocket 连接。

**导出类型：**
```typescript
PhonemeInfo { phoneme, startTime, endTime, confidence }
WordInfo { word, startTime, endTime, confidence }
ChatMessage {
  type: 'message' | 'audio' | 'phonemes' | 'error' | 'feedback_ack' | 'user_list' | 'login_ack' | 'user_created'
  text?, emotion?, audioBase64?, phonemes?, words?, durationMs?,
  sessionId?, messageId?, status?,
  actions?: string[]           // 动作 tag 列表
  sequenceIndex?: number       // 音频片段序号
  isLastChunk?: boolean        // 是否最后一段音频
  users?: { user_id: string; name: string; intimacy?: number }[];
  userId?: string;
  name?: string;
}
```

**导出函数：** `useWebSocket()`

| 返回值 | 类型 | 说明 |
|--------|------|------|
| `ws` | `Ref<WebSocket \| null>` | WebSocket 实例 |
| `isConnected` | `Ref<boolean>` | 是否已连接 |
| `isConnecting` | `Ref<boolean>` | 是否正在连接 |
| `lastMessage` | `Ref<ChatMessage \| null>` | 最近一条消息 |
| `messageQueue` | `Ref<ChatMessage[]>` | 消息队列（批量处理） |
| `error` | `Ref<string \| null>` | 错误信息 |
| `wsUrl` | `Ref<string>` | WebSocket URL |
| `connect()` | `() => Promise<void>` | 建立连接 |
| `disconnect()` | `() => void` | 断开连接 |
| `sendMessage(text)` | `(text: string) => boolean` | 发送文本消息 |
| `listUsers()` | `() => boolean` | 请求用户列表 |
| `switchUser(userId)` | `(id: string) => boolean` | 切换用户 |
| `createUser(name)` | `(name: string) => boolean` | 新建用户 |

#### `useChat.ts` — 聊天逻辑
管理对话状态、音频播放、音素口型同步。

**导出函数：** `useChat(onYvaineSpeak?, onAudioPlay?, onPhonemes?, onActions?)`

| 参数 | 类型 | 说明 |
|------|------|------|
| `onYvaineSpeak` | `(text, emotion?) => void` | AI 回复文本到达时的回调 |
| `onAudioPlay` | `(duration) => void` | 音频播放时的回调（回退口型） |
| `onPhonemes` | `(phonemes, emotion?, audioStartTime?) => void` | 音素时间轴数据到达，触发精确口型同步 |
| `onActions` | `(actions: string[]) => void` | 动作 tag 到达回调（如 `tilt_head`、`wave`） |

| 返回值 | 类型 | 说明 |
|--------|------|------|
| `history` | `Ref<ChatHistoryItem[]>` | 对话历史 |
| `isConnected` | `Ref<boolean>` | WebSocket 连接状态 |
| `isConnecting` | `Ref<boolean>` | 是否正在连接 |
| `isTyping` | `Ref<boolean>` | AI 是否正在生成 |
| `isPlaying` | `Ref<boolean>` | 音频是否正在播放 |
| `error` | `Ref<string \| null>` | 错误信息 |
| `send(text)` | `(text: string) => Promise<void>` | 发送消息 |
| `clearHistory()` | `() => void` | 清空对话历史 |
| `connect()` | `() => Promise<void>` | 连接后端 |
| `disconnect()` | `() => void` | 断开连接 |
| `stopAudio()` | `() => void` | 停止音频播放 |
| `sendFeedback(messageId, rating)` | `(id: string, r: 'good' \| 'bad') => void` | 提交评分 |
| `users` | `Ref<UserInfo[]>` | 用户列表 |
| `currentUser` | `Ref<UserInfo \| null>` | 当前登录用户 |
| `switchUser(userId)` | `(id: string) => void` | 切换用户（清空历史） |
| `createUser(name)` | `(name: string) => void` | 新建用户 |

**内部函数：**
- `decodeBase64Audio()` — base64 → Blob → Audio
- `enqueueAudio()` — 音频片段入队
- `playQueue()` — 顺序播放队列，每段 `playing` 时触发 phoneme 口型

#### `useLive2D.ts` — Live2D 模型控制
管理 Live2D 模型的加载、渲染、表情、动作、口型动画。

**导出函数：** `useLive2D()`

| 返回值 | 类型 | 说明 |
|--------|------|------|
| `app` | `Ref<PIXI.Application \| null>` | PixiJS 应用实例 |
| `model` | `Ref<Live2DModel \| null>` | Live2D 模型实例 |
| `currentFacial` | `Ref<string>` | 当前面部表情 ID |
| `currentEyes` | `Ref<string>` | 当前眼睛表情 ID |
| `currentMouth` | `Ref<string>` | 当前嘴部表情 ID |
| `currentHair` | `Ref<string>` | 当前发型表情 ID |
| `currentAccessories` | `Ref<Set<string>>` | 当前饰品集合 |
| `init(container)` | `(container: HTMLElement) => Promise<{app, canvas}>` | 初始化 PixiJS + 加载 Live2D 模型 |
| `resize(container)` | `(container: HTMLElement) => void` | 响应窗口大小变化 |
| `playMotion(group, index?)` | `(group: string, index?: number) => void` | 播放指定动作 |
| `setExpression(category, id)` | `(category: string, id: string) => void` | 设置指定分类的表情 |
| `clearExpression()` | `() => void` | 清除所有表情 |
| `speak(text?, emotion?, durationMs?)` | `(text?, emotion?, durationMs?) => void` | AI 说话（简易口型模式） |
| `speakWithPhonemes(phonemes, emotion?, audioStartTime?)` | `(phonemes: PhonemeInfo[], emotion?, audioStartTime?) => void` | AI 说话（音素精确口型同步） |
| `applyEmotion(emotion)` | `(emotion: string) => void` | 根据情绪标签应用表情和动作 |
| `startSpeaking(text?, durationMs?, speed?)` | `(text?, durationMs?, speed?) => void` | 开始说话动画 |
| `stopSpeaking()` | `() => void` | 停止说话动画 |
| `setParam(id, value)` | `(id: string, v: number) => void` | 直接设置模型参数（供动作映射用） |
| `mouseFollowEnabled` | `Ref<boolean>` | 鼠标跟随开关状态 |
| `setMouseFollow(enabled)` | `(enabled: boolean) => void` | 切换鼠标跟随，关闭时归零注视参数 |
| `destroy()` | `() => void` | 销毁模型和应用实例 |

**内部函数：**
- `getMouthShape(phoneme)` — 音素到口型参数映射
- `setPhonemeTimeline(phonemes)` — 设置音素时间轴
- `startSpeakingWithPhonemes(phonemes, audioStartTime?)` — 基于音素时间轴的精确口型同步
- `startSpeakingLegacy(text?, durationMs?, speed?)` — 旧版正弦波口型（无 phoneme 时的回退方案）

**情绪映射 (`EMOTION_MAP`)：**

| 情绪 | 面部 | 眼睛 | 动作 |
|------|------|------|------|
| 开心 | 脸红 | 爱心眼 | Tap (挥手) |
| 害羞 | 脸红 | 爱心眼 | - |
| 生气 | 生气 | 白眼 | - |
| 难过 | 流泪 | 正常眼 | - |
| 惊讶 | 惊讶 | 星星眼 | Tap |
| 疑惑 | 疑惑 | 正常眼 | - |
| 调皮 | 脸黑 | 星星眼 | Tap |
| 困倦 | - | 白眼 | - |

---

### 4. 常量 (Constants)

#### `live2d.ts` — 表情与动作常量

**导出的表情列表：**
- `EXPRESSIONS_FACIAL` — 面部：正常、脸红、脸黑、流泪、生气、惊讶、疑惑
- `EXPRESSIONS_EYES` — 眼睛：正常眼、星星眼、爱心眼、金钱眼、白眼
- `EXPRESSIONS_MOUTH` — 嘴巴：正常嘴、歪嘴右、歪嘴左、舌头
- `EXPRESSIONS_HAIR` — 发型：默认、马尾
- `EXPRESSIONS_ACCESSORIES` — 饰品（可多选）：猫耳、翅膀、王冠、手柄、直播套装

**导出的动作列表：**
- `MOTIONS` — 待机、挥手、媚眼

---

## 后端模块说明

### 1. `main.py` — FastAPI 入口

**职责**：只做三件事——创建 app、注册路由、启动服务。业务逻辑全部下沉到各域。

**从 `.env` 读取**：`PORT`、`HOST`、`USE_OLLAMA`、`OLLAMA_MODEL`、`DEEPSEEK_API_KEY`

**FastAPI 路由：**

| 路由 | 方法 | 说明 |
|------|------|------|
| `/` | GET | 服务状态检查 |
| `/health` | GET | 健康检查 |
| `/test-tts` | GET | TTS 合成测试 |
| `/test-tts-emotion` | GET | 带情感 TTS 测试 |
| `/feedback/stats` | GET | 反馈统计 |
| `/ws/chat` | WebSocket | 聊天通道（流式 + 句子切分 + TTS） |

**WebSocket 消息格式：**

- 客户端 → 服务端（登录）：`{"type": "login", "userId": "..."}`
- 客户端 → 服务端（用户列表）：`{"type": "list_users"}`
- 客户端 → 服务端（新建用户）：`{"type": "create_user", "name": "..."}`
- 客户端 → 服务端（聊天）：`{"text": "..."}`
- 客户端 → 服务端（评分）：`{"type": "feedback", "messageId": "xxx", "rating": "good"}`
- 服务端 → 客户端（登录确认）：`{"type": "login_ack", "userId": "...", "name": "..."}`
- 服务端 → 客户端（用户列表）：`{"type": "user_list", "users": [...]}`
- 服务端 → 客户端（新建用户）：`{"type": "user_created", "user_id": "...", "name": "..."}`
- 服务端 → 客户端（文本）：
  ```json
  {"type": "message", "text": "...", "emotion": "...", "actions": ["tilt_head"], "sessionId": "...", "messageId": "..."}
- 服务端 → 客户端（评分确认）：`{"type": "feedback_ack", "status": "ok", "messageId": "..."}`
- 服务端 → 客户端（音频片段）：`{"type": "audio", "audioBase64": "...", "phonemes": [...], "sequenceIndex": 0, "isLastChunk": false}`

**startup 钩子**：
- `_startup_lifecycle`：启动 `lifecycle_loop`，每 6h 跑一次 TTL 清理 / 衰减写回 / 话题归档 / 反思调度
- `_startup_warmup`：异步预热 ChromaDB（4 个 collection，串行 + 加锁，`asyncio.create_task` 不阻塞端口）

---

### 2. Core（编排层）

#### `core/chat_service.py`
- `ChatService.configure(provider, system_prompt)` — 注入 LLM 和人格
- `ChatService.chat_stream(user_message, session_id, message_id, addressed_to, target_user_id, sem_cache, room_id, proactive_conv_id, proactive_speaker, caller_holds_lock, reminder_memory_id, skip_memory, reminder_owner_name, proactive_note, reply_target, reply_target_name)` — 流式对话：记忆检索 → 注入 Prompt → LLM 流式 → 动作/对白分离 → 情绪解析 → 记忆提取 + 被动反思
  - `is_proactive` 三路判断：`proactive_conv_id is not None or reminder_memory_id is not None or bool(proactive_note)`
  - `proactive_note`：proactive 的统一 note（interject/reminder 走 `proactive_conv_id` / `reminder_memory_id`，social 走 `proactive_note`）
  - `reply_target` / `reply_target_name`：`【说话人】` / `【你在对谁说】` 标注（`"user"` 单聊 / `"all"` 广播）
  - `skip_memory`：reminder / social 精简记忆注入（reminder 只注入 identity_prefix + note）
  - `reminder_owner_name`：兼容旧调用，`proactive_note` 有值时优先
  - `no_reply` 参数已删除（死代码，`main.py` 的 `is_no_reply` 分支 `continue` 不调 chat_stream）
- `ChatService._get_global_lock()` — 全局串行锁（AI 唯一），to_ai 路径阻塞等锁，proactive 路径由 `maybe_interject` 外部先 `wait_for(0.02s)` 抢锁
- `ChatService._strip_pending_section(text)` — proactive 路径专用：按 `【` 分段剔除 `【你可能该回应的消息】` 段（memory_block 用 `【...】` 作为段落标题）
- `ChatService._post_turn_tasks(..., is_proactive=False)` — 收尾任务；`is_proactive=True` 时跳过 `extract_and_store`（触发源已在 `main.py` 跑过）
- `ChatService._maybe_self_review(session_id, user_id, user_name)` — 断开时若会话 ≥6 轮，触发主动回看
- `ChatService.clear_session(session_id)` — session 级清理：只清 `_relation_asked`/`_relation_pending` 的 session 级残留（ConversationStore 跨连接持久，不再按 session_id 清）
- `ChatService.conversations` — key = `f"ai:{user_id}"`（对话对象维度，跨连接持久）；`ai:ai_self` 是 proactive 统一上下文流

#### `core/action_parser.py`
- `ActionParser` — 流式状态机，支持括号跨 chunk 切分
- `feed(chunk)` → `(干净对白, 动作列表)`
- `flush()` — 收尾，丢弃未闭合括号
- `map_action_to_live2d(text)` — 动作文本 → 前端 tag

### 3. LLM 层

| 文件 | 说明 |
|------|------|
| `llm/base.py` | `LLMProvider` 接口，含 `chat()` 和 `chat_stream()` |
| `llm/ollama_provider.py` | 本地 Ollama，优先 `/api/chat` 流式，回退 `/api/generate` |
| `llm/deepseek_provider.py` | 云端 DeepSeek，SSE 流式 |

### 4. TTS 层

| 文件 | 说明 |
|------|------|
| `tts/facade.py` | `TTSService` 门面，按 `TTS_MODE` 路由到具体实现 |
| `tts/http.py` | HTTP V3 单向流式 |
| `tts/websocket.py` | WebSocket V3 单向流式 |
| `tts/bidi.py` | 双向流式，返回音频 + phoneme 时间轴 |

### 5. Memory 层

#### 文件职责

| 文件 | 职责 |
| :--- | :--- |
| `short_term.py` | `ConversationStore`：`history` 跨连接持久（`bind()` 调 `load_conversation_by_user` 按 `is_addressed_to_ai=1` 加载）；`add()` 带 `persist: bool = True`；proactive 路径 `persist=False`；写入固定 `session_id="ai_chat"` |
| `summarizer.py` | 已废弃，压缩由 `room.compressor` 接管 |
| `database/` | SQLite 十五表 CRUD + 迁移，拆包成 8 子模块（`_core`/`users`/`memories`/`rooms`/`conversations`/`feedback`/`workspace`/`relationships`），`__init__.py` re-export 保持 `from memory import database` 调用不变 |
| `vector_store.py` | ChromaDB 四 collection 读写（含 workspace_items） |
| `extractor.py` | 事实提取 → `user_memories`；`_SPEC_CORE` 含 `subject_name` 判定（提醒类 subject=被提醒人）+ `is_reminder` 判定（关键词命中强制 1，提醒类强制 `memory_layer="user"` + `scope="shared"`）+ `advance_hint` 解析；`memory_layer` 分流到 workspace；`mentioned_relations` 观察；被动反思 → `ai_behaviors` |
| `reflection.py` | 用户规律反思 → `ai_reflections`，含衰减/强化（C 方案） |
| `retriever.py` | 六段按需检索：核心事实 / 相关记忆 / 对用户的理解 / 学到的经验 / 工作话题 / 关系；`retrieve_user_memories` 过滤 `is_reminder=1` 的 event（提醒任务交给 proactive，普通 event 继续被动注入）；`_short_term_block` 摘要时间标注动态（`[X分钟前]`） |
| `room/router.py` | 消息路由：实体靠关键词，意图靠 `utterance_type` 五类；回答继承 / 追问 AI / 祈使句 / 指代旧话题 |
| `room/watcher.py` | 对 `is_addressed_to_ai=0` 的消息异步调 LLM，打标 `should_ai_respond`（只打标不执行） |
| `room/compressor.py` | 10 分钟循环：10 分钟前 ≥5 条 或 未压缩 ≥10 条 → LLM 压缩写 `conversation_summaries` |
| `injection_controller.py` | 纯规则注入决策：消费 Ruhui 概率 + 人名信号，决定注入哪几段 |
| `name_match.py` | 名字匹配：长名字优先占位，解决"凛"/"夏凛"包含关系 |
| `time_parser.py` | 中文时间表达 → 绝对日期（`parse_time_hint`）；`parse_advance_hint` 解析提前量（"提前30分钟" → 30） |
| `lifecycle.py` | TTL + 衰减（仅 user_memories）+ 话题归档（`run_lifecycle_once` 加 `list_stale_topics` → `archive_workspace_topic`，返回 `archived_topics`）+ 反思调度 + `purge_expired_summaries` |
| `workspace.py` | 工作记忆：话题匹配（LLM）+ 素材去重 + TTL 归档 + pending 迁移 |
| `relationship.py` | 关系网：三维更新 + 融合逻辑 + 隐私梯度 + AI 观察信号 |
| `user_manager.py` | 用户管理 + 声纹接口预留 |

#### 存储层结构（九层 + 3 辅助）

| 层 | 载体 | 存什么 | 生命周期 |
| :--- | :--- | :--- | :--- |
| 长期记忆·用户 | `user_memories` | `fact`/`event`/`emotion`，按 `subject_id`+`scope` 区分 | 7 天 × 0.85 衰减 + TTL + `expires_at` |
| 长期记忆·反思 | `ai_reflections` | AI 对某个用户的规律认知 | 不删，`importance < 0.4` 休眠不注入 |
| 长期记忆·行为 | `ai_behaviors` | AI 对自己的行为经验 | 不衰减、不删 |
| 工作记忆·话题 | `workspace_topics` | 项目/话题容器（title / summary / ttl_days / status） | TTL 到期归档（软归档，可恢复） |
| 工作记忆·素材 | `workspace_items` | 话题内的设定/角色/情节/想法/草稿 | 跟随话题，话题归档时一起沉眠 |
| 关系网·AI↔用户 | `ai_user_relationships` | 三维（familiarity / trust / intimacy / stage） | 每轮更新，不衰减 |
| 关系网·用户↔用户 | `user_user_relationships` | 融合后的关系（relation_type / closeness / is_mutual） | 每轮观察更新，不删 |
| 关系网·单方声明 | `relation_claims` | "谁说过和谁是什么关系" | 解除关系时删，不衰减 |
| 房间·房间 | `rooms` | 房间容器（room_id / room_name / owner / last_active_at） | 永久，默认 `room_default` |
| 房间·成员 | `room_members` | 谁在房间、`last_seen_at` | 登录 `join_room`，每轮 `touch_member`，30 分钟不发言自然离线 |
| 房间·摘要 | `conversation_summaries` | 10 分钟前对话的 LLM 摘要（start_id / end_id / summary） | 永久，注入时替代原始 |
| 短期记忆 | `conversation_history` | 场景内逐字对话（**房间级**，含 `room_id` / `is_addressed_to_ai` / `utterance_type` / `should_ai_respond` / `ai_responded`） | 3 天清理 |
| 当前上下文 | `ConversationStore.history` | 本次连接最近 10 轮（带 `created_at`，间隔 >30 分钟插时间断点） | 连接断开即清 |
| 反馈数据 | `feedback` | 👍/👎 手动 + 熵筛自动候选 | 永久，训练用 |

#### SQLite 十五表

| 表 | 关键字段 | 说明 |
| :--- | :--- | :--- |
| `users` | `user_id`, `name`, `voiceprint` | 用户 + `ai_self` |
| `user_memories` | `subject_id`, `scope`, `source_id`, `decay_applied_at`, `expires_at`, `is_reminder`, `advance_minutes`, `proactive_reminded_at` | 用户的事实/事件/情绪；`is_reminder=1` 是提醒任务（proactive 扫）；`advance_minutes` 提前量；`proactive_reminded_at` 已推送标记 |
| `ai_reflections` | `user_id`, `evidence_ids`, `importance` | AI 对用户的规律，importance < 0.4 休眠 |
| `ai_behaviors` | `user_id`, `source` | `source` 区分 `user_feedback`/`self_review` |
| `workspace_topics` | `user_id`, `title`, `summary`, `ttl_days`, `status`, `last_touched_at` | 工作话题容器 |
| `workspace_items` | `topic_id`, `item_type`, `content` | 话题素材（setting/character/plot/idea/draft） |
| `ai_user_relationships` | `user_id`, `familiarity`, `trust`, `intimacy`, `stage` | AI ↔ 每个用户的三维 |
| `user_user_relationships` | `user_a`, `user_b`, `relation_type`, `closeness`, `confidence`, `is_mutual`, `observed_sentiment`, `observed_mentions` | 用户间关系（融合后） |
| `relation_claims` | `claimant_id`, `target_id`, `relation_type`, `stated_closeness` | 单方声明（多对多，融合前） |
| `conversation_history` | `session_id`, `user_id`, `role`, `room_id`, `is_addressed_to_ai`, `utterance_type`, `should_ai_respond`, `ai_responded` | 房间对话逐字（3 天清理） |
| `rooms` | `room_id`, `room_name`, `owner_user_id`, `status`, `last_active_at` | 房间容器，默认 `room_default`（owner=`ai_self`） |
| `room_members` | `room_id`, `user_id`, `joined_at`, `last_seen_at`, `status` | 房间成员，30 分钟不发言自然离线 |
| `conversation_summaries` | `summary_id`, `room_id`, `start_id`, `end_id`, `summary`, `expires_at` | 房间对话摘要；`expires_at = created_at + 1 天`；`purge_expired_summaries` 只返回不删（防老消息复活），`load_room_context` 加 `expires_at > now` 过滤注入 |
| `feedback` | `manual_rating`, `entropy_score`, `value_tier`, `prompt_profile`, `user_message`, `ai_reply` | 训练数据源（自动熵筛 + 人工评价，所有对话入库） |
| `llm_traces` | `task_type`, `model`, `prompt`, `response`, `parsed_ok`, `prompt_version`, `message_id` | 结构化任务调用记录，供训练记忆提取模型；`message_id` 关联 `feedback` |

#### ChromaDB 四 collection

| collection | 对应表 | 检索方式 |
| :--- | :--- | :--- |
| `user_memories` | `user_memories` | `subject_id + scope + type` 过滤 |
| `ai_reflections` | `ai_reflections` | 按 `user_id` 过滤，`importance < 0.4` 不注入 |
| `ai_behaviors` | `ai_behaviors` | 全局，按 `triggered_by` 触发者亲密度加权（自己 1.0 / ai_self 0.7 / 别人 0.3×intimacy） |
| `workspace_items` | `workspace_items` | 按 `topic_id` 过滤（话题内去重） |

#### 写入规则

- `extract_and_store`：
  - `memory_layer=user` → `user_memories`（fact/event/emotion）
  - `memory_layer=workspace` → `workspace.record_item()`（话题匹配 + 素材去重）
  - `relation_info` 有值时 → `relation_claims` + `user_user_relationships`（融合后）
  - `mentioned_relations` 有值时 → `user_user_relationships.observed_sentiment`（滑动平均）
- `reflect_on_self`（被动反思，用户评价触发）→ 写 `ai_behaviors`，`source=user_feedback`
- `self_review`（主动回看，会话 ≥6 轮断开触发）→ 写 `ai_behaviors`，`source=self_review`
- `generate_reflections`（lifecycle 每轮都尝试，`should_reflect` 按自上次反思后新增量 ≥ 5）→ 写 `ai_reflections`，相近的衰减旧的
- `relationship.update_after_turn`（每轮对话同步）→ 更新 `ai_user_relationships`（familiarity+1，情绪词 intimacy+2，口头表扬/批评 trust±1）
- `save_auto_candidate`（每轮对话结束，`main.py` 的 `ws_chat` 里调用）→ `entropy.compute_entropy_score()` 打分，**所有对话都入库**（`value_tier` 记录 `high`/`medium`/`low`），人工救回时直接 `UPDATE manual_rating`，无需补插
- `save_feedback`（人工 👍/👎）→ 按 `message_id` upsert：已有自动行 `UPDATE manual_rating`，无行 `INSERT`（**不接关系网 trust**，独立数据）
- `room.router` 判 `to_user` → `extractor.extract_and_store(addressed_to="to_user", target_user_id=...)`，关于目标用户的信息 `scope` 强制 `shared`，并更新 `user_user_relationships.observed_sentiment`（默认 +0.2，含负面词 -0.5）
- `room.watcher`（非 `to_ai` 消息，异步）→ `conversation_history.should_ai_respond` 打标；should=1 且房间有活跃连接时由 `main.py` 的闭包调 `proactive.interject.maybe_interject` 触发当场插话
- `proactive.interject`（插话落地）→ `conversation_history.append_conversation(assistant)` + `feedback.manager.cache_pending` + `save_auto_candidate` + `maybe_trigger_compress`
- `room.compressor`（每 10 分钟 + append 后 `maybe_trigger_compress` 立即检查）→ 10 分钟前 ≥5 条 或 未压缩 ≥15 条（保留最新 5 条）→ 写 `conversation_summaries`（`expires_at = created_at + 1 天`），`llm_traces.task_type='compress'`

#### 语义判断（Ruhui）

`core/semantic_judge.py` 加载 Ruhui 0.8B LLM 后端，对当前 query 输出：

| 维度 | 用途 |
|---|---|
| `work_prob` | 是否在聊工作/项目/创作（noul） |
| `relation_prob` | 是否在聊人际关系/情感（noul） |
| `command_prob` | 是否在发起指令/请求（noul） |
| `utterance_type` | 五类概率分布（choice）：陈述事实 / 表达偏好 / 发起指令 / 指代旧话题 / 闲聊或提问 |

`injection_controller.select_injection` 消费概率 + 人名信号，纯规则计算：

- `command_prob` 取 noul 和 `utterance_type["发起指令"]` 的 max
- `work_score = work_prob − command_prob × 0.3`，`≥ 0.4` 注入工作话题
- `relation_score = relation_prob + 人名命中 × 0.3 − command_prob × 0.3`，`≥ 0.4` 注入关系段
- `utterance_type["指代旧话题"] ≥ 0.3` → `retrieve_user_memories` 提权（`top_k=8` / `max_chars=500` / `similarity≥0.3`）

名字匹配走 `name_match.py`：长名字优先占位，短名字跳过被占用的区间。关系网里有"凛"和"夏凛"时，"夏凛最近"只命中"夏凛"，"我和凛"只命中"凛"，"凛和夏凛"两个都命中。

实测延迟 500–700ms（CPU），首次加载 1–2 秒。

#### 时间解析（`time_parser`）

LLM 只负责识别时间表达并原样输出（`expires_at_hint`），计算交给函数：

- `parse_time_hint("今天下午2点")` → `2026-12-10T14:00`
- `parse_time_hint("今天中午11点40")` → `2026-12-10T11:40`
- `parse_time_hint("12月12日")` → `2026-12-12T00:00`
- 支持：今天/明天/后天/N天后/下周X/N月X日/月底/下月初，带具体时间（下午2点、中午11点40）
- 纯时间（“下午3点”）没有日期词时默认今天；如果今天该时间已过，顺延到明天
- 解析失败或时间已过 → 返回 `None`，`expires_at` 为空

只有 `type='event'` 才解析 `expires_at`，`fact`/`emotion` 一律 NULL。


#### 记忆融合（`user_memories`）

**在线写入**：发现同 `subject_id` + `scope` + `type` 的相近候选（`dist < 0.15`）时，写新记忆（`status='consolidated'`），旧记忆标 `status='pending_consolidate'` + `pending_new_id=新记忆ID`，**不调 LLM**。

**后台融合**：`lifecycle_loop` 每 6 小时扫 `pending_consolidate`，按 `pending_new_id` 分组，逐组调 `_llm_consolidate` 合并：

- 合并成功 → 新记忆 content 覆盖成综合版本，旧记忆 `status='superseded'`，`superseded_by=新ID`
- 合并失败 → 旧记忆恢复 `status='consolidated'`，不丢内容

`status` 取值：`consolidated`（可注入）/ `pending_consolidate`（等后台融合，不注入）/ `superseded`（已取代，不注入）。

**`update` / `invalidate` 路径**：LLM 明确输出 `action="update"` + `target_memory_id` 时，跳过融合候选检索，直接写新记忆 + 旧记忆 `status='superseded'`，在线完成，不等后台。


#### 衰减规则（仅 `user_memories`）

- 7 天未访问，每 7 天 × 0.85，按 `decay_applied_at` 幂等
- 下限：`fact` 0.5 / `event` 0.2 / `emotion` 0.1
- TTL：`event` 90 天、`emotion` 30 天、`fact` 永久
- `expires_at` 到期（精确时间点，无 importance 保护）→ 硬删
- `ai_reflections` / `ai_behaviors` **不衰减、不删**

#### 反思合并

- `dist < 0.1`（几乎重复）→ `importance +0.05`（强化，不新增）
- `0.1 ≤ dist < 0.3`（相近）→ LLM 合并成一条，更新旧反思，不新增
- `dist ≥ 0.3` → 全新反思，新增
- `importance < 0.4` 的反思休眠：**留在库中不删，检索时不注入**
- 休眠的反思被再次强化（`dist < 0.1`）可复活

#### 房间对话压缩（`room.compressor`）

独立 10 分钟循环（`compress_loop`）+ append 后的 `maybe_trigger_compress()` 轻量触发，两种触发：

- **常规**：10 分钟前的未压缩消息 ≥ 5 条
- **超量**：未压缩总数 ≥ 15 条（不等 10 分钟，保留最新 5 条不压）

`_write_summary` 写 `expires_at = created_at + 1 天`。`_compress_lock` 防并发。`_COMPRESS_PROMPT` 保信息版（保留时间性信息、约定/待办/承诺、关键原话引用）。`purge_expired_summaries` 删过期摘要 + 兼容历史 NULL 数据（`created_at < now - 1 天` 兜底清理）。

流程：`_select_uncompressed` 跳过已被 `conversation_summaries` 覆盖的 id 范围 → 拼对话文本 → LLM 压缩成 2-3 句 → 写 `conversation_summaries(start_id, end_id, summary)` → 埋点 `llm_traces.task_type='compress'`。

LLM 空返回重试 2 次，仍空则跳过。原始 `conversation_history` **不删**，注入时用 `load_room_context` 取 summary + 未压缩部分。

`summarizer.py` 已退役，`ConversationStore.summaries` 不再写入。


#### 房间记忆（`_short_term_block`）

`build_memory_block` 注入房间级上下文，与当前用户的 `ConversationStore.history` 是两条独立链路：

- **活跃成员**：`list_active_members("room_default", active_minutes=30)`，排除当前说话人 + AI 外的活跃人数也用于路由（`other_active_count`）
- **房间近期摘要**：`conversation_summaries` 最近 5 条（30 分钟前对话的 LLM 压缩）
- **房间内其他人的近期对话**：`conversation_history` 里未压缩部分（`id > max(end_id)`），过滤 `current_user_id`
- **待回应消息**：`list_pending_respond("room_default", minutes=30)`，`should_ai_respond=1` 且 `ai_responded=0` 的消息

房间记忆段**独立拼装，不参与 `max_total_chars` 截断**（截断只作用于记忆类 6 段）。


#### 长期记忆：工作记忆（workspace）

工作记忆与长期记忆**物理隔离**，存"当前正在创作/讨论的项目素材"，不污染 `user_memories`。

**分流判据**（`_COMMON_OUTPUT_SPEC` 里的 `memory_layer`）：

- `user`：关于人本身的稳定属性、喜好、长期目标、情绪
- `workspace`：当前创作/讨论的素材、设定、情节、角色
- **拿不准 → workspace**（工作记忆可恢复，长期记忆清理代价高）
- strong 模式不再强制 user，由 LLM 按内容性质判定

**话题匹配**：

- `_match_or_create_topic()`：LLM 从 active 话题里找匹配的，或新建
- 无 active 话题时跳过 LLM 直接新建（省一次 API）
- 话题内去重：`dist < 0.1` 视为重复，touch 不新增

**工作记忆生命周期**：

- 默认 `ttl_days = 7`，可被对话改写（30 天 / 90 天）
- 每次素材写入 → `last_touched_at = now`（自动续期）
- `lifecycle` 每 6h 扫 `last_touched_at + ttl_days < now` → `status='archived'`
- **归档是软归档**，用户重提话题时 `reactivate_workspace_topic` 恢复
- 注入时最多展示 2 个 active 话题 + 每个话题最近 3 条素材

**注入格式**（`retriever.build_memory_block` 第 5 段）：


**历史素材迁移**：`migrate_cleanup.py` 导出 `pending_workspace.json` → `workspace.import_pending()` 或手动 `migrate_pending_workspace.py` 定向插入。

#### 房间系统（`room/`）

**默认房间**：`room_default`（`渊鸢的房间`，owner=`ai_self`），登录时 `join_room` 自动加入，无新建房间功能。

**活跃判定**：每轮聊天消息 `touch_member` 更新 `last_seen_at`，`list_active_members(active_minutes=30)` 取 30 分钟内有发言的成员。**登录不算发言**——`join_room` 首次 INSERT 时 `last_seen_at` 写 `1970-01-01T00:00:00`（满足 `NOT NULL` 约束，且不会被 `list_active_members` 的 `last_seen_at > cutoff` 命中）。刚登录没说话的用户在 `build_memory_block` 里由当前用户显式补进成员列表。

**消息路由**（`room/router.py`）：

| 顺序 | 规则 | 结果 |
|---|---|---|
| 0 | 回答继承：上一条 `to_user` 且 target 是当前说话人，这句以 `没/是/对/嗯/好/不/有/在/行/可以` 开头 | `to_user` |
| 1 | 追问 AI：上一条 `speaker_id="ai_self"`，这句含问号或疑问词 | `to_ai` |
| 2 | `"你向/对/跟/给" + 她/他/它/人名` | `to_ai` |
| 3 | `"帮/为/给" + 渊鸢` 且无 `"帮我/你帮我/请帮"` | `to_user`（有提到其他人）或 `to_all` |
| 4 | 提 AI 名字 | `to_ai` |
| 5 | 提其他用户 | `to_user`（有"你"或名字在句首或 `cmd/chat/pref ≥ 0.35`） |
| 6 | "你们/大家/各位" | `other_active_count==0` → `to_ai`；否则 `to_all` |
| 7 | 祈使词（"和她说/转告/收尾/提醒"） | 有 `to_user` 上下文继承；否则 `to_ai` |
| 8 | `指代旧话题 ≥ 0.3` 或指代词（"那个/上次/之前"） | `to_ai` |
| 9 | `cmd ≥ 0.4` | `to_ai` |
| 10 | `pref ≥ 0.4` | `other_active_count==0` → `to_ai`；否则 `to_all` |
| 11 | 兜底 | `other_active_count==0` → `to_ai`；否则 `unknown` |

**非 `to_ai` 处理**（`main.py`）：`append_conversation(is_addressed_to_ai=0)` → 异步 `extract_and_store` + 异步 `mark_should_respond` → 发空 `message` 重置前端 `isTyping`。

**`to_ai`**：正常 `chat_stream`。AI 回复后把 `last_route_by_room` 标 `speaker_id="ai_self"`，供下一句"追问 AI"继承。

**`should_ai_respond` 消费**：

- **主路径（proactive 插话）**：`main.py` 里 watcher 打标后走 `_watch_and_interject` 闭包，should=1 且房间有活跃连接 → `proactive.interject.maybe_interject` 触发当场插话；全局冷却 15s + 全局锁（AI 唯一）+ 插话完成后 `mark_conv_responded(conv_id)` 精确标记
- **兜底路径**：房间无连接时跳过插话，消息留给下一轮 `to_ai` 的 `【你可能该回应的消息】` 段注入；`to_ai` 回复后 `mark_pending_responded` 房间级粗标记（兼容旧调用）


#### 长期记忆：关系网（relationships）

分两层：**AI ↔ 每个用户**（一对一）+ **用户 ↔ 用户**（社交图）。

**AI ↔ 用户（`ai_user_relationships`）**

| 维度 | 含义 | 更新时机 |
| :--- | :--- | :--- |
| `familiarity` | 聊过多少次 | 每轮 +1 |
| `trust` | 用户对 AI 的态度 | 对话中口头表扬 +1 / 批评 -1 |
| `intimacy` | 用户愿不愿意交心 | 情绪词 +2，写入 private 记忆 +1 |

分级：`stranger`（0-15）/ `acquaintance`（15-35）/ `friend`（35-60）/ `close`（60-80）/ `intimate`（80+）

**feedback 👍/👎 不接 trust**——feedback 是训练数据，和关系网独立。

**用户 ↔ 用户（社交图）**

分两层表：

- **`relation_claims`**（单方声明）：`claimant_id` → `target_id`，谁说过什么关系，独立记录
- **`user_user_relationships`**（融合后）：无向关系 + `closeness` + `is_mutual`

**融合公式**：
双方声明 + 类型一致 → closeness = 双方均值 × 0.9，mutual=1
单方声明 → closeness = stated × (0.4 + 0.5×min(1, mentions/10)) + observed×0.05
只有观察（无声明） → mentions < 5 时为 0；否则 max(0, observed) × 0.3
类型冲突 → relation=acquaintance, mutual=0


**关键设计**：

- **单方声明不能全信**：刚说完"是我朋友"，closeness 只有 0.20，看不到对方任何 shared 记忆
- **需要观察积累**：10 次正向互动后接近 0.49，才能看 fact；要双方确认才一跃到 0.81
- **只有观察不算数**：即使提及 10 次，无声明时 closeness 上限 0.30（防 AI 自己猜错）
- **观察用滑动平均**：`0.8×旧 + 0.2×新`，单次"夏凛好烦"不会让 closeness 暴跌

**双向确认**：

`_build_relation_hint` 两个触发场景：

1. **优先**：有人声称过和当前用户有关系，但当前用户还没确认 → 问当前用户
2. 用户提到 X 但关系未知 → 问用户

AI 问「你和夏凛是什么关系呀？」→ 缓存到 `_relation_pending[session_id]` → 用户答「朋友」（只说词，没主语）→ `_try_resolve_pending` 补上主语 → 写 claim + 融合。

**每个 session 每个名字只问一次**（`_relation_asked`）。

**隐私梯度**：

AI 能不能把「B 的某条记忆」告诉「正在对话的 A」= **三重判定**：

| 条件 | 说明 |
| :--- | :--- |
| `confidence ≥ 0.5` | AI 确定有关系 |
| `closeness ≥ 类型门槛` | A-B 关系够铁 |
| `intimacy ≥ 类型门槛` | A-AI 关系够熟 |

**类型门槛**：

| 记忆 type | 别人的 shared 门槛（closeness） |
| :--- | :--- |
| `fact` | 0.25 |
| `event` | 0.50 |
| `emotion` | 0.70 |

**自己的记忆**：对本人始终可见，不设 intimacy 门槛。隐私梯度只约束“B 的记忆能不能给正在对话的 A 看”。

**别人的 private：永不注入**（除非 B 明确授权给 A，当前不实现）。

**注入标注**：可见时前缀 `[你]` 或 `[夏凛·公开]`，让 LLM 知道来源。

#### 迁移脚本

```bash
# 记忆系统重构
python backend/migrate_restructure.py   # memories → user_memories / ai_reflections / ai_behaviors / feedback
python backend/migrate_chroma.py        # ChromaDB 重建三个 collection

# 记忆库整理（跑前先 dry-run 看计划）
python backend/migrate_cleanup.py              # 删过期/重复/一次性，导出 workspace 素材
python backend/migrate_cleanup.py --apply      # 实际执行（自动备份 memory.db）

# 工作记忆历史素材迁移
python backend/migrate_pending_workspace.py             # dry-run
python backend/migrate_pending_workspace.py --apply
```

#### 记忆管理 CLI
python backend/memory_cli.py list                          # 列出 user_memories
python backend/memory_cli.py stats                         # 统计
python backend/memory_cli.py list-nearby --threshold 0.25  # 列出相近记忆对（验证融合效果）

### 5.5 主动对话层（proactive）

**职责**：AI 主动发起对话。三个子任务全完成：

| 子任务 | 文件 | 触发 |
|---|---|---|
| 当场插话 | `interject.py` | watcher 打标 `should_ai_respond=1` |
| 任务型主动 | `reminders.py` | `user_memories` 的 `is_reminder=1` + `expires_at`（减 `advance_minutes`）到点 |
| 社交型主动 | `social.py` | 5 分钟扫环境（沉默/情绪/时段/热聊综合判断） |

**统一操作层 `scheduler.py`**：三个 trigger 都调 `schedule(kind, room_id, target_users, speaker, note, message_id, ...)` — 统一做「冷却检查 → 抢全局锁 → chat_stream → 写库 → 反馈缓存 → 推送 → TTS → on_complete 回调」。

**文件**：

| 文件 | 职责 |
|---|---|
| `connections.py` | 房间连接注册表 `room_id → {ws: ConnectionInfo}`，进程级单例 `registry` |
| `scheduler.py` | 统一操作层：锁/冷却/chat_stream/推送/反馈/TTS |
| `interject.py` | 触发判断 → `schedule(kind="interject")` |
| `reminders.py` | `reminder_loop`（动态 sleep：有快到的 reminder 提前醒）+ `scan_and_fire` → `schedule(kind="reminder")` |
| `social.py` | `social_loop`（5 分钟扫）+ `scan_and_fire`（环境判断 LLM）→ `schedule(kind="social")` |

**全局锁（AI 唯一）**：
- `ChatService._global_lock`；`scheduler.schedule` 抢（`wait_for_lock=True` 无限等 / `False` 0.05s 超时跳过）
- interject/social：`wait_for_lock=False`（跳过）
- reminder：`wait_for_lock=True`（无限等）

**全局冷却**（`scheduler` 里）：
- interject 15s
- social 15 分钟
- reminder **不冷却**

**proactive 的 speaker 统一 `ai_self` + `session_id="proactive"`**：
- `ConversationStore` key = `ai:ai_self`（AI 主动对话统一上下文流，不污染用户 store）
- `conversation_history` 的 assistant 挂 `user_id="ai_self"`、`session_id="proactive"`
- `chat_stream` 的 `touch_member` 对 `ai_self` skip；`_post_turn_tasks` 对 `ai_self` skip 关系更新

**`identity_prefix` 的 `【说话人】`/`【你在对谁说】`**：
- `reply_target="all"` → `【说话人】渊鸢（你自己）` + `【你在对谁说】ALL（房间里的所有人，公开广播）`（interject / social 对房间）
- `reply_target="user"` + `reply_target_name` → `【你在对谁说】凛（单独对话）`（reminder / to_ai）
- `if single_chat:` 才生成 `如果对方问'我是谁'...`

**任务型主动（reminders）**：
- `user_memories` 加 `is_reminder` / `advance_minutes` / `proactive_reminded_at`
- `extractor` 的 `is_reminder` 判定：关键词命中（"提醒/通知/叫她/叫他/喊/记得"）强制 1；提醒类强制 `memory_layer="user"`（前置在 workspace 分流之前）+ `scope="shared"`（防止 `subject≠speaker` 被私密过滤拦）
- `list_due_reminders` 扫 `is_reminder=1 AND expires_at IS NOT NULL AND proactive_reminded_at IS NULL`
- 触发时间 = `expires_at - advance_minutes`（`advance_minutes` 由 `parse_advance_hint` 解析）
- 目标用户：`subject_id`（`!= ai_self`）或 `user_id`（`subject_id == ai_self`）；不在线跳过，1 小时后标记已处理
- `_fire_reminder` → `schedule(kind="reminder", skip_memory=True, reply_target="user", reply_target_name=被提醒人)`；`on_complete` 回调 `mark_reminder_sent`

**社交型主动（social）**：
- 5 分钟扫一次；代码前置：`silence_minutes < 5` 热聊跳过；`list_active_members(30min)` 空（房间没人）跳过；AI 主动 < 15 分钟 / AI 回复 < 5 分钟跳过
- LLM 环境判断（`_SOCIAL_PROMPT`：最近 10 分钟对话 + 房间状态 + AI 上次主动/回复距今时间）→ `should_speak` / `reason` / `topic_hint`
- 深夜不 skip（prompt 引导"深夜适合关心，不聊重的话题"）
- `should_speak=1` → `schedule(kind="social", speaker=ai_self, reply_target="all", skip_memory=True)`
- `max_tokens=300` + JSON 截断兜底（正则拿 `should_speak`）
- `ai_active_minutes` / `ai_reply_minutes` 传进 prompt（修 LLM"刚回应过"幻觉）

**`is_reminder` event 不被动注入**：`retriever.retrieve_user_memories` 过滤 `is_reminder=1` 的 event（普通 event 继续被动注入）——避免被动提示和主动提醒双提

**连接注册**：
- `main.py` 的 `login` 分支：`await registry.register(room_id, ws, session_id, user_id, user_name)`
- `main.py` 的 `WebSocketDisconnect` / `Exception` 分支：`await registry.unregister(ws)`

**插话链路**：
非 to_ai 消息 → main.py append_conversation → 异步 watcher.mark_should_respond
↓ should == 1
maybe_interject(room_id, conv_id, registry)
├── 房间无连接 → 跳过（留给 to_ai 兜底注入）
├── 全局冷却中（15s）→ 跳过
├── AI 忙（全局锁被占，wait_for 0.05s 超时）→ 跳过
└── 触发插话：
chat_stream(proactive_speaker=..., proactive_conv_id=conv_id, caller_holds_lock=True)
├── proactive_note 临时拼进 llm_messages（不进 conv.history）
├── conv.add("user", proactive_note, persist=False)
├── conv.add("assistant", reply, persist=False)
├── 精准标记 mark_conv_responded(proactive_conv_id)
└── _post_turn_tasks 跳过 extract（触发源已在 main.py 跑过）
→ interject.py：
├── database.append_conversation(assistant, full_reply)
├── feedback.manager.cache_pending(message_id, feedback_context)
├── feedback.manager.save_auto_candidate(feedback_context)
├── maybe_trigger_compress（插话落地后立即检查）
└── 推送给房间所有活跃连接（type=message, proactive=True） + 逐句 TTS


**全局锁（AI 唯一）**：

- `ChatService._global_lock`（`asyncio.Lock`，懒加载）
- to_ai 路径：阻塞等锁
- proactive 路径：`maybe_interject` 外部先抢锁（`wait_for 0.05s`，抢不到就跳过插话），`chat_stream(caller_holds_lock=True)` 内部不再抢
- 保证"AI 只有一张嘴"，多人热聊时 B 的 to_ai 会等 A 回复完成

**全局冷却（15s）**：

- `proactive/interject.py` 的 `_last_proactive_at` + `_cooldown_lock`
- 冷却期间新触发的插话直接跳过
- 抢到锁后立刻打时间戳（失败也算"插过"，避免死循环重试）


### 6. Feedback 层

| 文件 | 说明 |
|------|------|
| `feedback/manager.py` | `save_feedback()` / `save_auto_candidate()` / `get_feedback_stats()`，写入 SQLite `feedback` 表；进程级 `pending_feedback`（`cache_pending` / `pop_pending`，供 `main.py` 和 `proactive/interject.py` 共享） |
| `feedback/entropy.py` | `compute_entropy_score()` / `_is_low_info()` / `_frag_repeat_penalty()`，对话熵计算与分级筛网（high / medium / low）；碎片化和重复惩罚对 user_message 和 ai_reply 都生效，防止“短句堆叠但字符熵高”被误判为 high |

---

### 6.5 LLM 调用参数

`LLMProvider.chat` / `chat_stream` 支持 `max_tokens` 参数，按调用点分开：

| 调用点 | `max_tokens` | 理由 |
|---|---|---|
| `chat_stream`（对话） | 800 | 回复 100–300 字，800 足够 |
| `extract_and_store`（提取） | 1500 | JSON 多字段，需要较大空间 |
| `reflect_on_self` / `self_review`（反思） | 500 | 1–2 条行为经验 |
| `room.watcher`（插话判断） | 200 | JSON 单条 `should_respond` + `reason` |
| `room.compressor`（压缩） | 400 | 2–3 句摘要 |

`extract_and_store` 空返回时重试 3 次，间隔 1.5 秒，3 次仍空则跳过。


### 7. Personality（人格设定）

#### `personality/system_prompt.txt`

"渊鸢"（Yvaine Astra）的完整人格设定，包含：

- **核心**：观测者型 AI 旅伴，"晚星"定位
- **立场**：自由、平等、忠诚
- **性格层次**：深邃理性、含蓄温柔、傲娇笨拙、独立自主
- **说话风格**：短句、口语、含蓄表达关心
- **行为准则**：提供建议但不代替决定

**强制输出格式**（文件末尾）：

1. 对白正文
2. 动作描写（如有肢体动作，用 `()` 包裹）
3. 情绪标签 `[情绪:xxx]`，13 个可选值

**关于记忆的约束**：没有明确记忆时不要编造主人的喜好或经历。

---

## 启动方式

### 1. 安装依赖

```bash
# 前端依赖（项目使用 pnpm）
pnpm install

# Python 后端依赖
cd backend
pip install -r requirements.txt
```

### 2. 下载嵌入模型（首次）

```powershell
$env:HF_ENDPOINT = "https://hf-mirror.com"
python -c "from huggingface_hub import snapshot_download; snapshot_download('BAAI/bge-small-zh-v1.5', local_dir=r'D:\Project\Yvaine_Astra_AI\backend\models\bge-small-zh')"
```

### 3. 配置环境变量

复制 `backend/.env.example` 为 `backend/.env`，填入必要的 API Key：

```env
# DeepSeek API（对话）
DEEPSEEK_API_KEY=your_key

# 火山引擎 TTS
VOLCANO_APPID=your_appid
VOLCANO_TOKEN=your_token
VOLCANO_VOICE_TYPE=zh_female_wanwanxiaohe_moon_bigtts
TTS_MODE=bidi

# 可选：本地 Ollama
USE_OLLAMA=false
OLLAMA_MODEL=qwen2.5:3b
```

### 4. 启动

```bash
# 开发模式（仅前端）
pnpm run dev

# Tauri 桌面模式（自动启动 Python 后端）
pnpm run tauri dev
```

---

## 数据流概览

### 对话主链路（流式）

```
用户输入
→ useChat.send() → WebSocket
→ core/chat_service.chat_stream()
    ├── room.router 消息路由：to_ai / to_user / to_all / unknown
    ├── memory/retriever 按需检索：
    │   ├── 房间内当前活跃的人（list_active_members）
    │   ├── 你可能该回应的消息（should_ai_respond=1 未回应）
    │   ├── 核心事实 / 相关记忆 / 反思 / 行为 / 工作话题 / 关系
    │   └── 房间近期摘要（conversation_summaries）+ 房间内其他人的近期对话（conversation_history）
    ├── 记忆提取分流：
    │   ├── user_memories：关于人的稳定信息
    │   ├── workspace：当前项目素材
    │   ├── relation_claims + user_user_relationships：关系声明
    │   └── user_user_relationships.observed_sentiment：情感观察
    ├── LLM 流式生成
    └── SentenceBuffer 句子切分
→ tts/facade 逐句合成音频
→ WebSocket 推送 message + audio 片段
→ useChat 音频队列顺序播放
→ useLive2D.speakWithPhonemes 口型同步
→ 异步后处理：
    ├── extractor.extract_and_store（to_ai 在 _post_turn_tasks 里，to_user 在 main.py 里）
    ├── room.watcher.mark_should_respond（非 to_ai 消息，打标 should_ai_respond；should=1 → proactive.interject）
    ├── room.compressor 每 10 分钟 + append 后 maybe_trigger_compress：10 分钟前 ≥5 条 / 未压缩 ≥15 条（保留最新 5 条）→ conversation_summaries（1 天 TTL）
    ├── llm_traces 埋点：extract / summarize / watcher / compress
    ├── feedback.manager.save_auto_candidate → feedback（所有对话入库）
    └── ConversationStore.add 溢出 → 直接丢最早的 4 条（summarizer 退役）
```


### 主动回看

```
WebSocket 断开
    ↓
本次会话 ≥ 6 轮？
    ├── 是 → extractor.self_review(最近 12 条对话)
    │        → AI 只看自己的回复 → 写入 ai_behaviors（source=self_review）
    └── 否 → 跳过
```

### 当场插话

非 to_ai 消息（不点名 AI 或对其他用户说）
    ↓
main.py: append_conversation(is_addressed_to_ai=0) + touch_member
    ↓
异步 watcher.mark_should_respond(conv_id) → LLM 判 should_ai_respond
    ↓ should == 1
maybe_interject(room_id, conv_id, registry)
    ├── 房间无连接 → 跳过，留给下一轮 to_ai 兜底注入
    ├── 全局冷却中 → 跳过
    ├── AI 忙 → 跳过（全局锁被占）
    └── 抢锁成功：
        chat_stream(proactive_speaker=..., proactive_conv_id=conv_id)
            ├── 注入 memory_block（含【你可能该回应的消息】段，但被 _strip_pending_section 剔除）
            ├── proactive_note 临时拼 llm_messages（不进 conv.history）
            ├── LLM 流式生成
            ├── 精确标记 mark_conv_responded(conv_id)
            └── _post_turn_tasks 跳过 extract
        → interject.py：
            ├── database.append_conversation(assistant)  ← 插话写进房间对话流
            ├── feedback.manager.cache_pending + save_auto_candidate
            ├── maybe_trigger_compress
            └── 推送给房间所有活跃连接（type=message, proactive=True）+ TTS 逐句
    ↓
全局冷却 15s 内不再触发插话

### 任务型主动（reminder）

user_memories 的 event（is_reminder=1 + expires_at 非空）
    ↓ reminder_loop 动态 sleep（有快到点的提前醒）
scan_and_fire → list_due_reminders（expires_at - advance_minutes <= now）
    ↓ 目标用户在线？
_fire_reminder → schedule(kind="reminder", skip_memory=True, reply_target="user", reply_target_name=被提醒人, wait_for_lock=True)
    ↓
chat_stream(proactive_speaker=ai_self, reminder_memory_id=memory_id, skip_memory=True, proactive_note=note)
    ├── identity_prefix（【说话人】渊鸢（你自己）+【你在对谁说】凛（单独对话）+ 如果对方问我是谁）
    ├── 不注入 memory_block（skip_memory）
    ├── LLM 生成提醒语
    └── 不标记 pending（由 scheduler 的 on_complete 回调 mark_reminder_sent）
→ scheduler: append_conversation(assistant, ai_self) + feedback cache + 推送 + TTS
→ on_complete → mark_reminder_sent

### 社交型主动（social）

social_loop 每 5 分钟扫
    ↓
代码前置：
    ├── list_active_members(30min) 空（房间没人）→ skip
    ├── silence_minutes < 5（热聊中）→ skip
    ├── AI 主动 < 15 分钟 → skip
    └── AI 回复 < 5 分钟 → skip
    ↓
LLM 环境判断（_SOCIAL_PROMPT）→ should_speak / reason / topic_hint
    ↓ should_speak == 1
schedule(kind="social", speaker=ai_self, reply_target="all", skip_memory=True, wait_for_lock=False)
    ↓
chat_stream(proactive_note=note, reply_target="all", skip_memory=True, proactive_speaker=ai_self)
    ├── identity_prefix（【说话人】渊鸢（你自己）+【你在对谁说】ALL（房间里的所有人，公开广播））
    ├── LLM 生成主动话题
    └── 无 pending 标记
→ scheduler: append_conversation(assistant, ai_self) + 推送 + TTS
    ↓
全局冷却 15 分钟内不再触发 social

### 用户规律反思

```
每次 lifecycle 循环（6h）都会尝试
    ↓
should_reflect(user_id, min_new=5)：自上次反思新增 fact+event ≥5？
    ├── 是 → generate_reflections
    │        → LLM 从 user_memories 归纳规律
    │        → 写入 ai_reflections（dist<0.1 强化，0.1-0.3 LLM 合并，≥0.3 新增）
    └── 否 → 跳过
```

### 记忆衰减

```
每 6 小时（启动时补跑一次）
    ↓
solidify_decay()
    ├── 只处理 user_memories
    ├── 起点 = max(last_accessed, decay_applied_at)
    ├── 7 天未访问 → 每 7 天 × 0.85
    ├── 下限：fact 0.5 / event 0.2 / emotion 0.1
    └── decay_applied_at 幂等，连续跑不重复衰减

ai_reflections / ai_behaviors：不衰减、不删
```

### 反馈回路（数据飞轮起点）

【自动链路（每轮必跑）】
每轮对话结束
  → main.py 的 ws_chat 调用 feedback/manager.save_auto_candidate()
  → entropy.compute_entropy_score() 打分
     （字符熵 + 长度 + 词汇丰富度 + 行为信号 + 回复深度 − 碎片化惩罚 − 重复惩罚）
  → 所有对话都写 feedback：entropy_score + value_tier（high/medium/low）
  → 低信息量寒暄打分很低，落 low，不删

【手动链路（可选）】
用户点击 👍/👎
  → WebSocket 发送 `{type: "feedback", "rating": "good"|"bad"}`
  → feedback/manager.save_feedback() 按 message_id upsert
  → 有自动行：UPDATE manual_rating；无行：INSERT
  → 自动排除但人工认可的对话，只需 UPDATE，不用补插

【导出】
  SELECT user_message, ai_reply, emotion
  FROM feedback
  WHERE (value_tier IN ('high','medium') OR manual_rating = 'good')
    AND (manual_rating IS NULL OR manual_rating != 'bad')
  ORDER BY entropy_score DESC;

  → 人工标 bad 的即使熵分高也会被排除

  → 未来：训练专属模型的原始数据


---

## 已知问题 / 待办

**已修复（历史）：**
- ChromaDB 并行预热 race → 改为串行 + `_get_collection` 加锁
- 短期记忆从旧到新截断 → 改为从新到旧累加
- prompt 花括号未双写导致 `KeyError`
- `insert_feedback` 误用不存在的 `feedback_id` 列 → 改为 `id AUTOINCREMENT` + `cur.lastrowid`
- `feedback` 表 `rating` 列混用语义（auto/good/bad/manual）→ 拆为 `value_tier`（自动分级）+ `manual_rating`（人工评价）
- `retriever` 七段全量注入 → 按需触发（工作话题/关系段/短期记忆按条件注入），`memory_block` 从 1016 字降到 297-632 字
- `extractor` spec 全量注入 → 拆分 `_SPEC_CORE` / `_SPEC_RELATION`，relation 规则只在人名命中时注入，prompt 从 2081 字降到 1057 字

**本轮已实现（proactive + 记忆修复）：**
- ✅ 主动对话三子任务：插话 / 任务型提醒 / 社交型主动（`proactive/scheduler.py` 统一调度）
- ✅ 连接注册表（`proactive/connections.py`）
- ✅ 全局锁（AI 唯一）+ 冷却（interject 15s / social 15min / reminder 不冷却）
- ✅ `to_ai` 路径 extract 缩进修复；重复写入修复（`ConversationStore.add()` 加 `persist` 参数）；`proactive_note` 不进 `conv.history`
- ✅ `join_room` NOT NULL 修复（首次 INSERT 用 `1970-01-01` 占位）；登录不算活跃
- ✅ `conversation_summaries` 1 天 TTL；`compressor` 修 covered 口径 + `INSERT OR REPLACE` + `_compress_lock` + 保信息版 prompt + 摘要时间动态
- ✅ `_strip_pending_section` 按 `【` 分段；`lifecycle` 加 workspace 归档
- ✅ `ConversationStore` key 改 `ai:{user_id}`（跨连接持久）；`_relation_asked` / `_relation_pending` key 改 `user_id`；`no_reply` 死代码删除
- ✅ `database.py` 拆包成 `memory/database/`（8 子模块 + re-export）
- ✅ `identity_prefix` 的 `【说话人】`/`【你在对谁说】`（`reply_target` / `reply_target_name`）
- ✅ `proactive` 的 speaker 统一 `ai_self` + `session_id="proactive"`（AI 主动对话统一上下文流 `ai:ai_self`）

**待办（backlog）：**
- 声纹识别（`user_manager` 接口已预留）
- **阶段 2（三层抽象）**：`ai/engine.py`（`AIEngine.perceive/respond/tick`）+ `environment/base.py`（`EnvironmentEvent` / `EnvironmentState` / `AIResponse`）+ `environment/room.py`（`RoomEnvironment`）；`chat_stream` 内部改成"消费事件 → 产响应"；`main.py` 的 `ws_chat` 拆 IO adapter + 环境调用
- TTS `45000292`（火山引擎配额）— 准备切换 GPT-SoVITS / Qwen3-TTS
- 设计债（阶段 2 重构时处理）：
  - `conversation_history` 双职责（ConversationStore 短期窗口 + 房间长期对话流共用表）
  - AI 回复挂触发者 `user_id` 名下（`_short_term_block` 过滤 `current_user_id` 时，凛看不到自己触发的 AI 插话；proactive 已统一 `ai_self`，to_ai 的 assistant 仍挂用户）
  - `no_reply` 死代码（已删）
- `_short_term_block` `max_chars` 500 → 2000（可选，长对话截断）
- `purge_expired_summaries` 改"不删只返回 + `load_room_context` 过滤过期"（如还没应用）
-火山TTS已掉线，准备切换GPT-SoVITS/Qwen3-TTS
- `collect.py` + `questions.json` 知识数据采集（bare profile）
- `pending_consolidate` 期间旧记忆降权 0.7 注入（当前被完全过滤）
- 别名表（`user_aliases` + `normalize_name`）
- workspace 跨用户协作（`subject_ids` 共享）
- 记忆库索引优化（`_daily_count` 改 range 查询，`solidify_decay` 加 WHERE 过滤）
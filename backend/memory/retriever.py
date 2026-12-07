# backend/memory/retriever.py
"""检索：用户记忆（private + shared）/ AI 反思 / AI 行为 / 短期记忆"""

from datetime import datetime
from . import database, vector_store, workspace, relationship

SCOPE_WEIGHT = {
    "private": 1.0,
    "shared": 0.85,
}

# 工作/创作相关词：命中才注入 workspace
_WORK_KEYWORDS = [
    "做", "写", "项目", "设定", "素材", "话题", "创作",
    "构建", "设计", "规划", "开发", "实现", "方案", "代码",
    "测试", "调试", "功能", "模块", "框架", "数据",
]

# 关系相关词：命中才注入关系段
_RELATION_KEYWORDS = [
    "朋友", "关系", "认识", "喜欢", "讨厌", "亲", "恋",
    "家人", "同事", "同学", "对手", "敌人", "闺蜜",
    "我们", "一起", "同伴", "对方", "他们", "她们",
]


def _get_known_names(current_user_id: str) -> list[str]:
    """除当前用户和 AI 外的已知人名，用于判断 query 是否提到某人"""
    try:
        conn = database.get_conn()
        rows = conn.execute(
            "SELECT name FROM users WHERE name IS NOT NULL AND name != '' "
            "AND user_id != ? AND user_id != 'ai_self'",
            (current_user_id,),
        ).fetchall()
        return [r["name"] for r in rows if r["name"] and len(r["name"]) >= 2]
    except Exception:
        return []

def _relative_time(created_at: str) -> str:
    try:
        created = datetime.fromisoformat(created_at)
        seconds = (datetime.now() - created).total_seconds()
        if seconds < 60:
            return "刚刚"
        if seconds < 3600:
            return f"{int(seconds // 60)}分钟前"
        if seconds < 86400:
            return f"{int(seconds // 3600)}小时前"
        if seconds < 172800:
            return "昨天"
        if seconds < 604800:
            return f"{int(seconds // 86400)}天前"
        return created.strftime("%m月%d日")
    except Exception:
        return ""


def _get_user_name(user_id: str) -> str:
    if user_id == "ai_self":
        return "你自己"
    conn = database.get_conn()
    row = conn.execute("SELECT name FROM users WHERE user_id = ?", (user_id,)).fetchone()
    if row and row["name"]:
        return row["name"]
    return user_id[:8]


# ========== 用户记忆 ==========
def retrieve_user_memories(
    query: str,
    current_user_id: str,
    top_k: int = 5,
    max_chars: int = 300,
) -> list[dict]:
    """用户记忆：自己的 private + 与他相关的 shared"""
    candidates = []

    # 1. 自己的私密
    candidates += vector_store.query_user_memories(
        query,
        where={"$and": [{"subject_id": current_user_id}, {"scope": "private"}]},
        top_k=top_k,
    )
    # 2. 与他相关的 shared（关于他，或他说的）
    candidates += vector_store.query_user_memories(
        query,
        where={"$and": [
            {"scope": "shared"},
            {"$or": [
                {"subject_id": current_user_id},
                {"source_id": current_user_id},
            ]},
        ]},
        top_k=top_k,
    )

    if not candidates:
        return []

    seen = set()
    unique = []
    for c in candidates:
        if c["memory_id"] in seen:
            continue
        seen.add(c["memory_id"])
        unique.append(c)

    scored = []
    for c in unique:
        similarity = 1.0 - c["distance"]
        if similarity < 0.4:
            continue
        meta = database.get_user_memory(c["memory_id"])
        if not meta:
            continue
        scope = meta.get("scope") or "private"
        imp = meta.get("importance", 0.5)
        score = similarity * (0.5 + imp) * SCOPE_WEIGHT.get(scope, 0.85)
        scored.append({
            "memory_id": meta["memory_id"],
            "content": meta["content"],
            "scope": scope,
            "subject_id": meta.get("subject_id", ""),
            "source_id": meta.get("source_id", ""),
            "importance": imp,
            "created_at": meta.get("created_at", ""),
            "score": score,
            "type": meta.get("type", ""),
        })

    scored.sort(key=lambda x: x["score"], reverse=True)

    # 隐私梯度：按当前 intimacy 和记忆类型/scope 过滤
    current_intimacy = relationship.get_intimacy(current_user_id)

    result = []
    total_chars = 0
    for item in scored:
        visible, prefix = relationship.check_memory_visibility(
            {
                "type": item.get("type", "fact"),
                "scope": item.get("scope", "private"),
                "subject_id": item.get("subject_id", ""),
            },
            current_user_id,
            current_intimacy,
        )
        if not visible:
            print(
                f"[Retriever] 🔒 隐私过滤: {item['content'][:30]} "
                f"(type={item.get('type')}, scope={item.get('scope')})",
                flush=True,
            )
            continue

        item["prefix"] = prefix
        if total_chars + len(item["content"]) > max_chars:
            break
        result.append(item)
        total_chars += len(item["content"])
        database.touch_user_memory(item["memory_id"])

    return result


# ========== AI 反思 ==========
def retrieve_reflections(query: str, current_user_id: str, top_k: int = 3) -> list[dict]:
    """AI 对当前用户的规律认知，独立 collection，不衰减"""
    candidates = vector_store.query_reflections(query, current_user_id, top_k=top_k * 2)
    if not candidates:
        return []

    result = []
    for c in candidates:
        similarity = 1.0 - c["distance"]
        if similarity < 0.35:   # 反思是规律，太宽会注入无关内容
            continue
        conn = database.get_conn()
        row = conn.execute(
            "SELECT * FROM ai_reflections WHERE reflection_id = ?", (c["memory_id"],)
        ).fetchone()
        if not row:
            continue
        # 衰减到 0.4 以下的反思不注入（保留在库，可复活）
        if row["importance"] < 0.4:
            print(
                f"[Retriever] 💤 休眠反思跳过: imp={row['importance']:.2f} | {row['content'][:30]}",
                flush=True,
            )
            continue
        result.append(dict(row))
        if len(result) >= top_k:
            break
    return result


# ========== AI 行为经验 ==========
def retrieve_behaviors(query: str, top_k: int = 5) -> list[dict]:
    """AI 通用的行为经验，不区分用户"""
    candidates = vector_store.query_behaviors(query, top_k=top_k * 2)
    if not candidates:
        return []

    result = []
    for c in candidates:
        similarity = 1.0 - c["distance"]
        if similarity < 0.3:
            continue
        conn = database.get_conn()
        row = conn.execute(
            "SELECT * FROM ai_behaviors WHERE behavior_id = ?", (c["memory_id"],)
        ).fetchone()
        if not row:
            continue
        result.append(dict(row))
        if len(result) >= top_k:
            break
    return result


# ========== 短期记忆 ==========
def _short_term_block(
    session_id: str,
    current_user_id: str,
    days: int = 3,
    max_chars: int = 800,
) -> str:
    if not session_id:
        return ""
    try:
        rows = database.load_recent_conversations(session_id, days=days, limit=40)
    except Exception as e:
        print(f"[Memory] ⚠️ 加载短期记忆失败: {e}", flush=True)
        return ""
    if not rows:
        return ""

    # 从新到旧累加（rows 是旧→新，reversed 后变新→旧），优先保留最近的
    lines = []
    total = 0
    for r in reversed(rows):
        name = r["user_name"] or (r["user_id"][:8] if r["user_id"] != "ai_self" else "渊鸢")
        speaker = name if r["role"] == "user" else "渊鸢"
        content = r["content"].replace("\n", " ").replace("\r", " ").strip()
        rel = _relative_time(r["created_at"])
        line = f"- [{rel}] {speaker}：{content[:60]}"
        if total + len(line) > max_chars:
            break
        lines.append(line)
        total += len(line)

    if not lines:
        return ""
    # 反转回对话顺序（旧→新）
    lines.reverse()
    return "【近期对话】\n" + "\n".join(lines)


# ========== 组装 ==========
def build_memory_block(
    query: str,
    current_user_id: str,
    current_user_name: str = "对方",
    session_id: str = "",
    max_total_chars: int = 1200,
) -> str:
    """
    按需七段注入：
      1. 核心事实（永远）
      2. 话题相关记忆（按 query 检索）
      3. 对用户的理解（按 query 检索）
      4. 学到的经验（按 query 检索）
      5. 工作话题（query 含工作词才注入）
      6. 关系状态（query 含人名或关系词才注入）
      7. 短期记忆（不注入，ConversationStore.history 已覆盖）
    """
    parts = []

    # 判断当前对话是否涉及工作/关系
    need_workspace = any(k in query for k in _WORK_KEYWORDS)
    known_names = _get_known_names(current_user_id)
    has_known_name = any(n in query for n in known_names)
    has_relation_word = any(k in query for k in _RELATION_KEYWORDS)
    need_relation = has_known_name or has_relation_word

    # 1. 核心事实（永远注入）
    core = database.get_core_memories(current_user_id, limit=5)
    if core:
        core_lines = "\n".join(
            f"- [{_relative_time(m['created_at'])}] {m['content']}" for m in core
        )
        parts.append(f"【关于「{current_user_name}」的核心事实】\n{core_lines}")

    # 2. 话题相关用户记忆
    core_ids = {m["memory_id"] for m in core}
    topic = [
        m for m in retrieve_user_memories(query, current_user_id)
        if m["memory_id"] not in core_ids
    ]
    if topic:
        parts.append("【相关记忆】\n" + "\n".join(
            f"- [{_relative_time(m['created_at'])}] {m.get('prefix', '')} {m['content']}"
            for m in topic
        ))

    # 3. AI 对这个人的理解
    reflections = retrieve_reflections(query, current_user_id)
    if reflections:
        parts.append("【你对这个人的理解】\n" + "\n".join(
            f"- {r['content']}" for r in reflections
        ))

    # 4. AI 学到的经验
    behaviors = retrieve_behaviors(query)
    if behaviors:
        parts.append("【你从过往学到的经验】\n" + "\n".join(
            f"- {b['content']}" for b in behaviors
        ))

    # 5. 工作话题（按需）
    if need_workspace:
        ws_block = workspace.get_workspace_block(current_user_id)
        if ws_block:
            parts.append(ws_block)
    else:
        print(f"[Retriever] ⏭️ 跳过工作话题（query 不含工作词）", flush=True)

    # 6. 关系状态（按需）
    if need_relation:
        rel_block = relationship.get_relationship_block(current_user_id, current_user_name)
        if rel_block:
            parts.append(rel_block)
            reason = "命中人名" if has_known_name else "命中关系词"
            print(f"[Retriever] 📎 注入关系段（{reason}）", flush=True)
    else:
        print(f"[Retriever] ⏭️ 跳过关系段（query 不含人名/关系词）", flush=True)

    # 7. 短期记忆：不再注入，ConversationStore.history 已覆盖最近 10 轮
    #    如将来需要跨用户上下文，再加回来

    if not parts:
        return ""

    # 兜底：总长超过上限时从低优先级段开始删
    while parts and sum(len(p) for p in parts) > max_total_chars:
        removed = parts.pop()
        print(f"[Retriever] ✂️ 截断低优先级段（{len(removed)} 字）", flush=True)

    if not parts:
        return ""
    result = "\n\n" + "\n\n".join(parts) + "\n"
    print(f"[Retriever] 📄 memory_block: {len(result)} 字 / {len(parts)} 段", flush=True)
    return result
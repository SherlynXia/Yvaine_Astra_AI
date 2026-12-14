# backend/memory/retriever.py
"""检索：用户记忆（private + shared）/ AI 反思 / AI 行为 / 短期记忆"""

from datetime import datetime
from . import database, vector_store, workspace, relationship
from core.semantic_judge import judge_injection
from .name_match import has_any_name

SCOPE_WEIGHT = {
    "private": 1.0,
    "shared": 0.85,
}


def _get_known_names(current_user_id: str) -> list[str]:
    """除当前用户和 AI 外的已知人名，用于判断 query 是否提到某人"""
    try:
        conn = database.get_conn()
        rows = conn.execute(
            "SELECT name FROM users WHERE name IS NOT NULL AND name != '' "
            "AND user_id != ? AND user_id != 'ai_self'",
            (current_user_id,),
        ).fetchall()
        return [r["name"] for r in rows if r["name"]]
    except Exception:
        return []


def _has_name_in_query(query: str, names: list[str]) -> bool:
    """长名字优先占位，短名字跳过重叠区间"""
    return has_any_name(query, names)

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
        # pending / superseded 不注入（pending 等后台融合，superseded 已被取代）
        if meta.get("status", "consolidated") != "consolidated":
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
def retrieve_behaviors(query: str, current_user_id: str, top_k: int = 5) -> list[dict]:
    """AI 行为经验，按触发者亲密度加权：自己触发的 1.0，别人触发的按 intimacy 打折"""
    intimacy = relationship.get_intimacy(current_user_id)  # 0-100
    weight = intimacy / 100.0

    candidates = vector_store.query_behaviors(query, top_k=top_k * 3)
    if not candidates:
        return []

    result = []
    conn = database.get_conn()
    for c in candidates:
        similarity = 1.0 - c["distance"]
        if similarity < 0.3:
            continue
        row = conn.execute(
            "SELECT behavior_id, content, importance, source, triggered_by FROM ai_behaviors "
            "WHERE behavior_id = ?",
            (c["memory_id"],),
        ).fetchone()
        if not row:
            continue

        triggered_by = row["triggered_by"] or "ai_self"
        if triggered_by == current_user_id:
            weight_score = 1.0
        elif triggered_by == "ai_self":
            weight_score = 0.7
        else:
            weight_score = 0.3 * weight
            if weight_score < 0.1:
                continue  # 亲密度太低，不参考别人的偏好

        score = similarity * weight_score
        result.append({
            "behavior_id": row["behavior_id"],
            "content": row["content"],
            "importance": row["importance"],
            "source": row["source"],
            "triggered_by": triggered_by,
            "score": score,
        })

    result.sort(key=lambda x: x["score"], reverse=True)
    return result[:top_k]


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
        # 只保留其他用户说的话，当前用户的话由 ConversationStore.history 负责
        rows = [r for r in rows if r["user_id"] != current_user_id]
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
    return "【房间内其他人的近期对话（当前对话人不在其中）】\n" + "\n".join(lines)


# ========== 组装 ==========
def build_memory_block(
    query: str,
    current_user_id: str,
    current_user_name: str = "对方",
    session_id: str = "",
    max_total_chars: int = 1200,
) -> str:
    """
    按需注入：组装层，不碰概率、不碰阈值。
    """
    from core.semantic_judge import judge_injection
    from .injection_controller import select_injection

    parts = []

    # 语义信号
    sem = judge_injection(query)
    known_names = _get_known_names(current_user_id)
    has_known_name = _has_name_in_query(query, known_names)

    # 注入决策（纯规则，在 injection_controller 里）
    decision = select_injection(sem, has_known_name)

    need_workspace = decision["inject_workspace"]
    need_relation = decision["inject_relation"]

    ut = sem.get("utterance_type", {})
    ut_top = max(ut, key=ut.get) if ut else "?"
    ut_conf = ut.get(ut_top, 0.0) if ut else 0.0

    print(
        f"[Retriever] 🧠 sem: work={sem.get('work_prob', 0):.2f} "
        f"relation={sem.get('relation_prob', 0):.2f} "
        f"command={sem.get('command_prob', 0):.2f} "
        f"ut={ut_top}({ut_conf:.2f}) "
        f"| decision: ws={need_workspace} rel={need_relation} "
        f"(ws_score={decision['work_score']:.2f}, rel_score={decision['relation_score']:.2f}) "
        f"known_name={has_known_name}",
        flush=True,
    )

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
    behaviors = retrieve_behaviors(query, current_user_id)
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
        print(f"[Retriever] ⏭️ 跳过工作话题（ws_score={decision['work_score']:.2f} < 0.4）", flush=True)

    # 6. 关系状态（按需）
    if need_relation:
        rel_block = relationship.get_relationship_block(current_user_id, current_user_name)
        if rel_block:
            parts.append(rel_block)
            reason = "命中人名" if has_known_name else f"rel_score={decision['relation_score']:.2f}"
            print(f"[Retriever] 📎 注入关系段（{reason}）", flush=True)
    else:
        print(f"[Retriever] ⏭️ 跳过关系段（rel_score={decision['relation_score']:.2f} < 0.4）", flush=True)

    # 7. 短期记忆：多用户房间才注入，单人 session 省 token
    try:
        conn = database.get_conn()
        user_count = conn.execute(
            "SELECT COUNT(DISTINCT user_id) FROM conversation_history "
            "WHERE session_id = ? AND created_at > datetime('now', '-3 days')",
            (session_id,),
        ).fetchone()[0]
    except Exception:
        user_count = 0

    if user_count >= 2:
        short_term = _short_term_block(session_id, current_user_id, max_chars=500)
        if short_term:
            parts.append(short_term)
            print(f"[Retriever] 📎 注入短期记忆（多用户房间，{user_count} 人）", flush=True)
    elif user_count == 1:
        print(f"[Retriever] ⏭️ 跳过短期记忆（单用户 session）", flush=True)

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
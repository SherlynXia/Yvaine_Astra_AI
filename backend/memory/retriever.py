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
    similarity_threshold: float = 0.4,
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
        if similarity < similarity_threshold:
            continue
        meta = database.get_user_memory(c["memory_id"])
        if not meta:
            continue
        # superseded 永久不注入；pending_consolidate 降权注入
        mem_status = meta.get("status", "consolidated")
        if mem_status == "superseded":
            continue
        # 提醒任务（is_reminder=1）不被动注入：全部交给 proactive/reminders.py 主动提醒
        # 普通 event（is_reminder=0）继续按正常规则注入
        if meta.get("type") == "event" and meta.get("is_reminder"):
            continue

        scope = meta.get("scope") or "private"
        imp = meta.get("importance", 0.5)
        score = similarity * (0.5 + imp) * SCOPE_WEIGHT.get(scope, 0.85)
        if mem_status == "pending_consolidate":
            score *= 0.7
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
def _short_term_block(room_id: str, current_user_id: str, max_chars: int = 2000, days: int = 3) -> str:
    """房间内其他人的近期对话 + 压缩摘要。分段预算：摘要 1200 + 对话 400"""
    if not room_id:
        return ""
    try:
        ctx = database.load_room_context(room_id, days=days, limit=40)
    except Exception as e:
        print(f"[Memory] ⚠️ 加载房间上下文失败: {e}", flush=True)
        return ""

    parts = []

    # 1. 压缩摘要
    if ctx.get("summaries"):
        summary_lines = []
        for s in ctx["summaries"][-5:]:
            rel = _relative_time(s.get("created_at", ""))
            summary_lines.append(f"- [{rel}] {s['summary']}")
        summary_block = "【房间近期摘要】\n" + "\n".join(summary_lines)
        if len(summary_block) > 1200:
            summary_block = summary_block[:1200] + "…"
        parts.append(summary_block)

    # 2. 未压缩的近期对话
    msgs = [m for m in ctx.get("messages", []) if m["user_id"] != current_user_id]
    if msgs:
        lines = []
        for r in msgs[-20:]:
            name = r["user_name"] or r["user_id"][:8]
            speaker = name if r["role"] == "user" else "渊鸢"
            content = r["content"].replace("\n", " ").strip()[:60]
            rel = _relative_time(r["created_at"])
            lines.append(f"- [{rel}] {speaker}：{content}")
        dialogue_block = "【房间内其他人的近期对话】\n" + "\n".join(lines)
        if len(dialogue_block) > 400:
            dialogue_block = dialogue_block[:400] + "…"
        parts.append(dialogue_block)

    if not parts:
        return ""
    return "\n\n".join(parts) + "\n"

# ========== 组装 ==========
def build_memory_block(
    query: str,
    current_user_id: str,
    current_user_name: str = "对方",
    session_id: str = "",
    max_total_chars: int = 1200,
    sem_cache: dict | None = None,
) -> str:
    """
    按需注入：组装层，不碰概率、不碰阈值。
    """
    from core.semantic_judge import judge_injection
    from .injection_controller import select_injection

    parts = []

    # 语义信号：有缓存用缓存，避免重复调 Ruhui
    sem = sem_cache if sem_cache else judge_injection(query)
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

    # 0. 房间内当前活跃的人（最近 30 分钟说过话的成员）
    try:
        members = database.list_active_members("room_default", active_minutes=30)
        member_ids = {m["user_id"] for m in members}
        member_lines = []
        if current_user_id not in member_ids:
            member_lines.append(f"- {current_user_name}（你，刚进来）")
        for m in members:
            name = m.get("user_name") or m["user_id"][:8]
            rel = _relative_time(m["last_seen_at"])
            if m["user_id"] == current_user_id:
                member_lines.append(f"- {name}（你，{rel}说过话）")
            else:
                member_lines.append(f"- {name}（{rel}说过话）")
        member_lines.append("- 渊鸢（你）")
        if member_lines:
            parts.append(
                "【房间内当前活跃的人】（这是你对房间的感知，不要直接念出\"名单\"这个词，用自然的话回答）\n"
                + "\n".join(member_lines)
            )
            print(f"[Retriever] 👥 活跃成员: {len(members) + (1 if current_user_id not in member_ids else 0)} 人", flush=True)
    except Exception as e:
        print(f"[Retriever] ⚠️ 加载房间成员失败: {e}", flush=True)

    # 0.5 最近 should_ai_respond=1 的消息，提示 AI 该回应
    try:
        pending = database.list_pending_respond("room_default", minutes=30, limit=3)
        if pending:
            lines = []
            for r in pending:
                name = r["user_name"] or r["user_id"][:8]
                rel = _relative_time(r["created_at"])
                lines.append(f"- [{rel}] {name}：{r['content'][:80]}")
            parts.append(
                "【你可能该回应的消息】（这些是房间里别人说的，你之前判断过值得插话，还没回应）\n"
                + "\n".join(lines)
            )
            print(f"[Retriever] 💬 待回应消息: {len(pending)} 条", flush=True)
    except Exception as e:
        print(f"[Retriever] ⚠️ 加载待回应消息失败: {e}", flush=True)

    # 1. 核心事实（永远注入）
    core = database.get_core_memories(current_user_id, limit=5)
    if core:
        core_lines = "\n".join(
            f"- [{_relative_time(m['created_at'])}] {m['content']}" for m in core
        )
        parts.append(f"【关于「{current_user_name}」的核心事实】\n{core_lines}")

    # 2. 话题相关用户记忆（指代旧话题时提高检索权重）
    core_ids = {m["memory_id"] for m in core}
    ref_prob = float(sem.get("utterance_type", {}).get("指代旧话题", 0.0))
    if ref_prob >= 0.3:
        rec_top_k, rec_max_chars, rec_sim = 8, 500, 0.3
        print(
            f"[Retriever] 🔙 指代旧话题({ref_prob:.2f})，提高旧记忆检索权重 "
            f"top_k={rec_top_k} sim={rec_sim}",
            flush=True,
        )
    else:
        rec_top_k, rec_max_chars, rec_sim = 5, 300, 0.4

    topic = [
        m for m in retrieve_user_memories(
            query, current_user_id,
            top_k=rec_top_k, max_chars=rec_max_chars,
            similarity_threshold=rec_sim,
        )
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

    # 7. 短期记忆：独立拼，不参与 max_total_chars 截断（是房间感知的核心）
    short_term_str = ""
    try:
        conn = database.get_conn()
        user_count = conn.execute(
            "SELECT COUNT(DISTINCT user_id) FROM conversation_history "
            "WHERE room_id = 'room_default' AND created_at > datetime('now', '-3 days')",
        ).fetchone()[0]
    except Exception:
        user_count = 0

    if user_count >= 2:
        short_term = _short_term_block("room_default", current_user_id, max_chars=2000)
        if short_term:
            short_term_str = short_term
            print(f"[Retriever] 📎 注入短期记忆（多用户房间，{user_count} 人）", flush=True)
    elif user_count == 1:
        print(f"[Retriever] ⏭️ 跳过短期记忆（单用户 session）", flush=True)

    # 截断只作用于“记忆类”段（核心事实/相关/理解/经验/工作/关系）
    while parts and sum(len(p) for p in parts) > max_total_chars:
        removed = parts.pop()
        print(f"[Retriever] ✂️ 截断低优先级段（{len(removed)} 字）", flush=True)

    if not parts and not short_term_str:
        return ""

    result = ""
    if parts:
        result += "\n\n" + "\n\n".join(parts) + "\n"
    if short_term_str:
        result += "\n" + short_term_str + "\n"

    seg_count = len(parts) + (1 if short_term_str else 0)
    print(f"[Retriever] 📄 memory_block: {len(result)} 字 / {seg_count} 段", flush=True)
    return result
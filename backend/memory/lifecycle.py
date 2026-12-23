# backend/memory/lifecycle.py
"""记忆生命周期：只作用于 user_memories（TTL + 衰减）；ai_reflections / ai_behaviors 不衰减"""

import asyncio
from datetime import datetime
from . import database, vector_store
from .reflection import generate_reflections
from .extractor import _llm_consolidate
from memory import database

# 只对 user_memories 生效
TYPE_TTL_DAYS = {
    "fact": None,
    "event": 90,
    "emotion": 30,
}
IMPORTANCE_PROTECT = 0.8

DECAY_IDLE_DAYS = 7
DECAY_RATE = 0.85
DECAY_FLOOR_MAP = {
    "fact": 0.5,
    "event": 0.2,
    "emotion": 0.1,
}


def apply_decay(meta: dict) -> tuple[float, str | None]:
    mtype = meta.get("type", "fact")
    base = meta.get("importance", 0.5)
    created = meta.get("created_at") or ""
    last_access = meta.get("last_accessed") or created
    last_decay = meta.get("decay_applied_at") or created

    start = max(last_access, last_decay)
    if not start:
        return base, None

    try:
        start_dt = datetime.fromisoformat(start)
    except Exception:
        return base, None

    days = (datetime.now() - start_dt).days
    if days < DECAY_IDLE_DAYS:
        return base, None

    periods = days // DECAY_IDLE_DAYS
    floor = DECAY_FLOOR_MAP.get(mtype, 0.2)
    new_imp = max(floor, round(base * (DECAY_RATE ** periods), 3))

    if new_imp >= base:
        return base, None
    return new_imp, datetime.now().isoformat()


def solidify_decay() -> int:
    conn = database.get_conn()
    rows = conn.execute(
        "SELECT memory_id, type, importance, created_at, last_accessed, decay_applied_at FROM user_memories"
    ).fetchall()

    updates = []
    for r in rows:
        new_imp, new_at = apply_decay(dict(r))
        if new_at is not None:
            updates.append((new_imp, new_at, r["memory_id"]))

    if updates:
        conn.executemany(
            "UPDATE user_memories SET importance = ?, decay_applied_at = ? WHERE memory_id = ?",
            updates,
        )
        conn.commit()
        print(f"[Memory] 📉 衰减写回: {len(updates)} 条", flush=True)
    return len(updates)


def run_lifecycle_once() -> dict:
    conn = database.get_conn()
    now = datetime.now()

    purged = database.purge_old_conversations(days=3)
    if purged:
        print(f"[Memory] 🧹 清理旧对话历史: {purged} 条", flush=True)

    expired_ids = database.purge_expired_memories()
    for mid in expired_ids:
        vector_store.delete_user_memory(mid)
    if expired_ids:
        print(f"[Memory] 🧹 清理过期事件: {len(expired_ids)} 条", flush=True)

    # 过期房间摘要清理（NULL 兼容 + expires_at 到期）
    summary_ids = database.purge_expired_summaries()
    if summary_ids:
        print(f"[Memory] 🧹 清理过期房间摘要: {len(summary_ids)} 条", flush=True)

    # 工作话题归档（last_touched_at + ttl_days < now）
    archived_topics = 0
    try:
        stale = database.list_stale_topics(now.isoformat())
        for t in stale:
            database.archive_workspace_topic(t["topic_id"])
            archived_topics += 1
        if archived_topics:
            print(f"[Memory] 📦 归档过期话题: {archived_topics} 个", flush=True)
    except Exception as e:
        print(f"[Memory] ⚠️ 话题归档失败: {e}", flush=True)

    rows = conn.execute(
        "SELECT memory_id, type, importance, last_accessed, created_at FROM user_memories"
    ).fetchall()
    deleted = 0
    for r in rows:
        ...
        # 原有逻辑不变
    conn.commit()
    decayed = solidify_decay()
    return {
        "deleted": deleted,
        "decayed": decayed,
        "purged": purged,
        "expired": len(expired_ids),
        "archived_topics": archived_topics,
    }

async def process_consolidation_queue(provider) -> dict:
    """后台融合：扫 pending_consolidate，按 pending_new_id 分组，逐组 LLM 综合"""
    pending = database.list_pending_consolidate()
    print(f"[Consolidate] 🔍 队列扫描: {len(pending)} 条 pending", flush=True)
    if not pending:
        return {"groups": 0, "merged": 0, "recovered": 0}

    # 按 pending_new_id 分组
    groups: dict[str, list[dict]] = {}
    for row in pending:
        new_id = row["pending_new_id"]
        groups.setdefault(new_id, []).append(row)

    merged_count = 0
    recovered_count = 0

    for new_id, olds in groups.items():
        new_mem = database.get_user_memory(new_id)
        if not new_mem:
            # 新记忆不在了，旧记忆恢复
            for old in olds:
                database.set_status(old["memory_id"], "consolidated")
                vector_store.update_user_memory_metadata(
                    old["memory_id"], {"status": "consolidated"}
                )
            recovered_count += len(olds)
            continue

        old_contents = [o["content"] for o in olds]
        # 去掉和新记忆完全相同的内容，避免 LLM 做无用功
        old_contents = [c for c in old_contents if c and c != new_mem["content"]]
        if not old_contents:
            for old in olds:
                database.mark_superseded(
                    old["memory_id"], new_id=new_id, reason="duplicate"
                )
                vector_store.update_user_memory_metadata(
                    old["memory_id"],
                    {"status": "superseded", "superseded_by": new_id},
                )
            merged_count += 1
            continue

        merged = await _llm_consolidate(provider, old_contents, new_mem["content"])

        if merged and merged != new_mem["content"]:
            database.update_memory_content(new_id, merged)
            vector_store.update_user_memory(new_id, merged)
            for old in olds:
                database.mark_superseded(
                    old["memory_id"], new_id=new_id, reason="consolidate"
                )
                vector_store.update_user_memory_metadata(
                    old["memory_id"],
                    {"status": "superseded", "superseded_by": new_id},
                )
            merged_count += 1
            print(
                f"[Consolidate] 🔀 合并 {len(olds)} 条 → {merged[:50]}",
                flush=True,
            )
        else:
            # LLM 失败，旧记忆恢复
            for old in olds:
                database.set_status(old["memory_id"], "consolidated")
                vector_store.update_user_memory_metadata(
                    old["memory_id"], {"status": "consolidated"}
                )
            recovered_count += len(olds)
            print(
                f"[Consolidate] ⚠️ 合并失败，{len(olds)} 条恢复 consolidated",
                flush=True,
            )

    print(
        f"[Consolidate] ✅ 本轮: {len(groups)} 组，合并 {merged_count}，恢复 {recovered_count}",
        flush=True,
    )
    return {"groups": len(groups), "merged": merged_count, "recovered": recovered_count}
async def lifecycle_loop(provider, interval_hours: float = 6.0):
    await asyncio.sleep(60)

    try:
        await asyncio.to_thread(run_lifecycle_once)
    except Exception as e:
        print(f"[Memory] ⚠️ 启动生命周期失败: {e}", flush=True)

    while True:
        try:
            result = await asyncio.to_thread(run_lifecycle_once)
            if result["deleted"] or result["decayed"] or result["expired"] or result.get("archived_topics"):
                print(
                    f"[Memory] 🧹 生命周期: 清理 {result['deleted']}，衰减 {result['decayed']}，"
                    f"过期 {result['expired']}，归档话题 {result.get('archived_topics', 0)}",
                    flush=True,
                )

            ids = database.purge_expired_summaries()
            if ids:
                print(f"[Memory] 🧹 清理过期房间摘要: {len(ids)} 条", flush=True)

            # 后台融合
            try:
                await process_consolidation_queue(provider)
            except Exception as e:
                print(f"[Consolidate] ⚠️ 融合队列失败: {e}", flush=True)


            # 每轮都尝试反思，should_reflect 内部按「自上次反思后的新增量」判断，天然幂等
            users = database.get_conn().execute(
                "SELECT DISTINCT user_id FROM user_memories WHERE user_id != 'ai_self'"
            ).fetchall()
            for (uid,) in users:
                try:
                    await generate_reflections(provider, uid)
                except Exception as e:
                    print(f"[Reflection] ⚠️ 用户 {uid[:8]} 反思失败: {e}", flush=True)

        except Exception as e:
            print(f"[Memory] ⚠️ 生命周期失败: {e}", flush=True)

        await asyncio.sleep(interval_hours * 3600)
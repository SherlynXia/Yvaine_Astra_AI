"""关系网（AI↔用户 / 用户↔用户 / 关系声明 / 观察）"""
import uuid
from ._core import get_conn, _now

def get_or_create_ai_user_relationship(user_id: str) -> dict:
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM ai_user_relationships WHERE user_id = ?", (user_id,)
    ).fetchone()
    if row:
        return dict(row)
    now = _now()
    conn.execute(
        "INSERT INTO ai_user_relationships (user_id, created_at, updated_at) VALUES (?, ?, ?)",
        (user_id, now, now),
    )
    conn.commit()
    return {
        "user_id": user_id, "familiarity": 0.0, "trust": 0.0, "intimacy": 0.0,
        "stage": "stranger", "interaction_count": 0,
        "positive_count": 0, "negative_count": 0, "last_interaction": None,
    }

def get_ai_user_relationship(user_id: str) -> dict | None:
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM ai_user_relationships WHERE user_id = ?", (user_id,)
    ).fetchone()
    return dict(row) if row else None

def update_ai_user_relationship(user_id: str, **fields) -> None:
    """只更新指定字段，安全白名单"""
    allowed = {
        "familiarity", "trust", "intimacy", "stage",
        "interaction_count", "positive_count", "negative_count", "last_interaction",
    }
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return
    updates["updated_at"] = _now()
    cols = ", ".join(f"{k} = ?" for k in updates)
    conn = get_conn()
    conn.execute(
        f"UPDATE ai_user_relationships SET {cols} WHERE user_id = ?",
        list(updates.values()) + [user_id],
    )
    conn.commit()

def _normalize_pair(uid1: str, uid2: str) -> tuple[str, str]:
    return (uid1, uid2) if uid1 <= uid2 else (uid2, uid1)

def get_user_user_relationship(uid1: str, uid2: str) -> dict | None:
    a, b = _normalize_pair(uid1, uid2)
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM user_user_relationships WHERE user_a = ? AND user_b = ?", (a, b)
    ).fetchone()
    return dict(row) if row else None

def upsert_user_user_relationship(
    uid1: str,
    uid2: str,
    relation_type: str,
    confidence: float,
    evidence: str = "",
    is_mutual: int = 0,
    allow_overwrite: bool = False,
    closeness: float | None = None,
) -> str:
    """建立/更新关系。

    - 同类型：confidence 取 max（多次确认强化）
    - 类型不同 / allow_overwrite=True：覆盖（关系升级/降级/修正）
    - closeness=None 时保留旧值（INSERT 时默认 0）
    """
    a, b = _normalize_pair(uid1, uid2)
    now = _now()
    conn = get_conn()
    row = conn.execute(
        "SELECT relation_id, relation_type, confidence, is_mutual, closeness "
        "FROM user_user_relationships "
        "WHERE user_a = ? AND user_b = ?",
        (a, b),
    ).fetchone()

    if row:
        old_type = row["relation_type"]
        old_conf = row["confidence"]
        old_closeness = row["closeness"] or 0.0
        new_mutual = 1 if (is_mutual or row["is_mutual"]) else 0

        # closeness：传入值优先，没传保留旧值
        new_closeness = closeness if closeness is not None else old_closeness

        if allow_overwrite or old_type != relation_type:
            # 覆盖：关系变更
            if old_type != relation_type:
                print(
                    f"[Relation] 🔄 关系变更: {old_type} → {relation_type} "
                    f"(conf {old_conf:.2f} → {confidence:.2f})",
                    flush=True,
                )
            conn.execute(
                "UPDATE user_user_relationships SET relation_type = ?, confidence = ?, "
                "closeness = ?, evidence = ?, is_mutual = ?, updated_at = ? WHERE relation_id = ?",
                (relation_type, confidence, new_closeness, evidence,
                 new_mutual, now, row["relation_id"]),
            )
        else:
            # 同类型：强化 confidence
            new_conf = max(old_conf, confidence)
            conn.execute(
                "UPDATE user_user_relationships SET confidence = ?, closeness = ?, "
                "evidence = ?, is_mutual = ?, updated_at = ? WHERE relation_id = ?",
                (new_conf, new_closeness, evidence, new_mutual, now, row["relation_id"]),
            )
        conn.commit()
        return row["relation_id"]

    rid = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO user_user_relationships "
        "(relation_id, user_a, user_b, relation_type, closeness, confidence, evidence, "
        "is_mutual, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (rid, a, b, relation_type,
         closeness if closeness is not None else 0.0,
         confidence, evidence, 1 if is_mutual else 0, now, now),
    )
    conn.commit()
    return rid

def list_user_relations(user_id: str, min_confidence: float = 0.5) -> list[dict]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM user_user_relationships "
        "WHERE (user_a = ? OR user_b = ?) AND confidence >= ? "
        "ORDER BY confidence DESC",
        (user_id, user_id, min_confidence),
    ).fetchall()
    return [dict(r) for r in rows]

def invalidate_user_user_relationship(uid1: str, uid2: str) -> int:
    """解除关系：双向删除所有声明 + 最终关系记录。"""
    a, b = _normalize_pair(uid1, uid2)
    conn = get_conn()

    # 1. 双向删除 claims（凛→夏凛、夏凛→凛）
    conn.execute(
        "DELETE FROM relation_claims WHERE "
        "(claimant_id = ? AND target_id = ?) OR (claimant_id = ? AND target_id = ?)",
        (a, b, b, a),
    )

    # 2. 删除最终关系记录
    n = conn.execute(
        "DELETE FROM user_user_relationships WHERE user_a = ? AND user_b = ?", (a, b)
    ).rowcount

    conn.commit()
    return n

def upsert_relation_claim(
    claimant_id: str,
    target_id: str,
    relation_type: str,
    stated_closeness: float = 0.3,
    confidence: float = 0.9,
    evidence: str = "",
    source: str = "user_stated",
) -> str:
    """写入/更新一条单方声明。"""
    now = _now()
    conn = get_conn()
    row = conn.execute(
        "SELECT claim_id FROM relation_claims "
        "WHERE claimant_id = ? AND target_id = ? AND source = ?",
        (claimant_id, target_id, source),
    ).fetchone()
    if row:
        conn.execute(
            "UPDATE relation_claims SET relation_type = ?, stated_closeness = ?, "
            "confidence = ?, evidence = ?, updated_at = ? WHERE claim_id = ?",
            (relation_type, stated_closeness, confidence, evidence, now, row["claim_id"]),
        )
        conn.commit()
        return row["claim_id"]

    cid = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO relation_claims "
        "(claim_id, claimant_id, target_id, relation_type, stated_closeness, "
        "confidence, evidence, source, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (cid, claimant_id, target_id, relation_type, stated_closeness,
         confidence, evidence, source, now, now),
    )
    conn.commit()
    return cid

def get_relation_claim(claimant_id: str, target_id: str, source: str = "user_stated") -> dict | None:
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM relation_claims WHERE claimant_id = ? AND target_id = ? AND source = ?",
        (claimant_id, target_id, source),
    ).fetchone()
    return dict(row) if row else None

def delete_relation_claims(uid1: str, uid2: str) -> int:
    """解除关系时，双向删除所有声明。"""
    conn = get_conn()
    n = conn.execute(
        "DELETE FROM relation_claims WHERE "
        "(claimant_id = ? AND target_id = ?) OR (claimant_id = ? AND target_id = ?)",
        (uid1, uid2, uid2, uid1),
    ).rowcount
    conn.commit()
    return n

def update_observed_sentiment(uid1: str, uid2: str, sentiment: float) -> None:
    """记录一次"提到对方"的观察，滑动平均更新情感值。"""
    a, b = _normalize_pair(uid1, uid2)
    conn = get_conn()
    now = _now()
    row = conn.execute(
        "SELECT relation_id, observed_sentiment, observed_mentions "
        "FROM user_user_relationships WHERE user_a = ? AND user_b = ?",
        (a, b),
    ).fetchone()
    if not row:
        # 还没有关系记录，先建一条占位
        rid = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO user_user_relationships "
            "(relation_id, user_a, user_b, relation_type, closeness, confidence, "
            "observed_sentiment, observed_mentions, created_at, updated_at) "
            "VALUES (?, ?, ?, 'unknown', 0, 0, ?, 1, ?, ?)",
            (rid, a, b, sentiment, now, now),
        )
    else:
        # 滑动平均：0.8×旧 + 0.2×新
        new_sentiment = row["observed_sentiment"] * 0.8 + sentiment * 0.2
        conn.execute(
            "UPDATE user_user_relationships SET observed_sentiment = ?, "
            "observed_mentions = observed_mentions + 1, updated_at = ? "
            "WHERE relation_id = ?",
            (new_sentiment, now, row["relation_id"]),
        )
    conn.commit()

def get_observed(uid1: str, uid2: str) -> tuple[float, int]:
    """返回 (observed_sentiment, observed_mentions)。无记录时 (0.0, 0)。"""
    a, b = _normalize_pair(uid1, uid2)
    conn = get_conn()
    row = conn.execute(
        "SELECT observed_sentiment, observed_mentions "
        "FROM user_user_relationships WHERE user_a = ? AND user_b = ?",
        (a, b),
    ).fetchone()
    if not row:
        return 0.0, 0
    return row["observed_sentiment"] or 0.0, row["observed_mentions"] or 0

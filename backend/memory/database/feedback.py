"""反馈 + LLM 调用记录"""
import json
from pathlib import Path
from ._core import get_conn, _now

def insert_feedback(
    message_id: str,
    session_id: str,
    user_id: str,
    user_message: str,
    ai_reply: str,
    emotion: str,
    tts_emotion: str,
    entropy_score: float | None = None,
    value_tier: str = "low",
    manual_rating: str | None = None,
    prompt_profile: str = "default",
) -> int:
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO feedback "
        "(message_id, session_id, user_id, user_message, ai_reply, "
        " emotion, tts_emotion, entropy_score, value_tier, manual_rating, "
        " prompt_profile, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            message_id, session_id, user_id, user_message, ai_reply,
            emotion, tts_emotion, entropy_score, value_tier, manual_rating,
            prompt_profile, _now(),
        ),
    )
    conn.commit()
    return cur.lastrowid

def insert_llm_trace(
    task_type: str,
    model: str,
    prompt: str,
    response: str,
    parsed_ok: int = 1,
    prompt_version: str = "v1",
    message_id: str = "",
) -> None:
    conn = get_conn()
    conn.execute(
        "INSERT INTO llm_traces "
        "(task_type, model, prompt, response, parsed_ok, prompt_version, message_id, created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (task_type, model, prompt, response, parsed_ok, prompt_version, message_id, _now()),
    )
    conn.commit()

def get_feedback_stats() -> dict:
    conn = get_conn()
    total = conn.execute("SELECT COUNT(*) FROM feedback").fetchone()[0]
    good = conn.execute(
        "SELECT COUNT(*) FROM feedback WHERE manual_rating = 'good'"
    ).fetchone()[0]
    bad = conn.execute(
        "SELECT COUNT(*) FROM feedback WHERE manual_rating = 'bad'"
    ).fetchone()[0]
    high = conn.execute(
        "SELECT COUNT(*) FROM feedback WHERE value_tier = 'high'"
    ).fetchone()[0]
    return {"total": total, "good": good, "bad": bad, "high": high}

def export_feedback_jsonl(filepath: str = "") -> int:
    """导出训练用 JSONL：高价值 + 人工认可，排除人工标 bad"""
    import json
    if not filepath:
        filepath = str(Path(__file__).parent.parent.parent / "training" / "feedback_good.jsonl")
    conn = get_conn()
    rows = conn.execute(
        "SELECT user_message, ai_reply, emotion, user_id FROM feedback "
        "WHERE (value_tier IN ('high','medium') OR manual_rating = 'good') "
        "  AND (manual_rating IS NULL OR manual_rating != 'bad') "
        "ORDER BY created_at"
    ).fetchall()
    Path(filepath).parent.mkdir(parents=True, exist_ok=True)
    with open(filepath, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps({
                "user_message": r["user_message"],
                "ai_reply": r["ai_reply"],
                "emotion": r["emotion"],
                "user_id": r["user_id"],
            }, ensure_ascii=False) + "\n")
    return len(rows)

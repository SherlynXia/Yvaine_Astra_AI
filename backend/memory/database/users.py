"""用户表"""
from ._core import get_conn, _now

def get_or_create_user(user_id: str, name: str = "") -> dict:
    conn = get_conn()
    row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
    if row:
        conn.execute("UPDATE users SET last_seen_at = ? WHERE user_id = ?", (_now(), user_id))
        conn.commit()
        return dict(row)
    conn.execute(
        "INSERT INTO users (user_id, name, first_seen_at, last_seen_at) VALUES (?, ?, ?, ?)",
        (user_id, name, _now(), _now()),
    )
    conn.commit()
    return {"user_id": user_id, "name": name, "intimacy": 0}

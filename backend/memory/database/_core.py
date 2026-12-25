"""数据库连接 + 建表 + 迁移"""
import sqlite3
from datetime import datetime
from pathlib import Path

DB_PATH = Path(__file__).parent.parent.parent / "data" / "memory.db"
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

_conn: sqlite3.Connection | None = None

def get_conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        _conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _init_tables()
    return _conn

def _init_tables():
    conn = get_conn()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            user_id       TEXT PRIMARY KEY,
            name          TEXT DEFAULT '',
            voiceprint    BLOB,
            first_seen_at TEXT,
            last_seen_at  TEXT,
            intimacy      INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS user_memories (
            memory_id        TEXT PRIMARY KEY,
            user_id          TEXT NOT NULL,
            subject_id       TEXT NOT NULL,
            type             TEXT NOT NULL,
            content          TEXT NOT NULL,
            scope            TEXT NOT NULL,
            source_id        TEXT NOT NULL,
            importance       REAL DEFAULT 0.5,
            created_at       TEXT NOT NULL,
            last_accessed    TEXT NOT NULL,
            access_count     INTEGER DEFAULT 0,
            decay_applied_at TEXT NOT NULL,
            expires_at       TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_um_user ON user_memories(user_id);
        CREATE INDEX IF NOT EXISTS idx_um_recent ON user_memories(scope, created_at);

        CREATE TABLE IF NOT EXISTS ai_reflections (
            reflection_id TEXT PRIMARY KEY,
            user_id       TEXT NOT NULL,
            content       TEXT NOT NULL,
            importance    REAL DEFAULT 0.8,
            evidence_ids  TEXT,
            created_at    TEXT NOT NULL,
            last_accessed TEXT NOT NULL,
            access_count  INTEGER DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_ar_user ON ai_reflections(user_id);

        CREATE TABLE IF NOT EXISTS ai_behaviors (
            behavior_id   TEXT PRIMARY KEY,
            user_id       TEXT NOT NULL,
            content       TEXT NOT NULL,
            importance    REAL DEFAULT 0.7,
            source        TEXT NOT NULL,
            created_at    TEXT NOT NULL,
            last_accessed TEXT NOT NULL,
            access_count  INTEGER DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_ab_user ON ai_behaviors(user_id);

        CREATE TABLE IF NOT EXISTS conversation_history (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id  TEXT NOT NULL,
            user_id     TEXT NOT NULL,
            role        TEXT NOT NULL,
            content     TEXT NOT NULL,
            created_at  TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_conv_session_user ON conversation_history(session_id, user_id, id);

        CREATE TABLE IF NOT EXISTS feedback (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            message_id    TEXT NOT NULL,
            session_id    TEXT NOT NULL,
            user_id       TEXT NOT NULL,
            user_message  TEXT NOT NULL,
            ai_reply      TEXT NOT NULL,
            emotion       TEXT,
            tts_emotion   TEXT,
            entropy_score REAL,
            value_tier    TEXT DEFAULT 'low',
            manual_rating TEXT DEFAULT NULL,
            created_at    TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_feedback_tier ON feedback(value_tier, created_at);
        CREATE INDEX IF NOT EXISTS idx_feedback_manual ON feedback(manual_rating);
        
        CREATE TABLE IF NOT EXISTS rooms (
            room_id        TEXT PRIMARY KEY,
            room_name      TEXT NOT NULL,
            owner_user_id  TEXT NOT NULL,
            status         TEXT DEFAULT 'active',
            created_at     TEXT NOT NULL,
            last_active_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS room_members (
            room_id      TEXT NOT NULL,
            user_id      TEXT NOT NULL,
            joined_at    TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            status       TEXT DEFAULT 'active',
            PRIMARY KEY (room_id, user_id)
        );
        CREATE INDEX IF NOT EXISTS idx_room_members_active
            ON room_members(room_id, status, last_seen_at);

        CREATE TABLE IF NOT EXISTS workspace_topics (
            topic_id        TEXT PRIMARY KEY,
            user_id         TEXT NOT NULL,
            subject_ids     TEXT DEFAULT '[]',
            title           TEXT NOT NULL,
            summary         TEXT DEFAULT '',
            status          TEXT DEFAULT 'active',
            ttl_days        INTEGER DEFAULT 7,
            created_at      TEXT NOT NULL,
            last_touched_at TEXT NOT NULL,
            item_count      INTEGER DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_wt_user ON workspace_topics(user_id, status, last_touched_at);
        CREATE INDEX IF NOT EXISTS idx_wt_recent ON workspace_topics(status, last_touched_at);

        CREATE TABLE IF NOT EXISTS workspace_items (
            item_id         TEXT PRIMARY KEY,
            topic_id        TEXT NOT NULL,
            item_type       TEXT DEFAULT 'setting',
            content         TEXT NOT NULL,
            created_at      TEXT NOT NULL,
            last_touched_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_wi_topic ON workspace_items(topic_id, created_at);

        CREATE TABLE IF NOT EXISTS ai_user_relationships (
            user_id           TEXT PRIMARY KEY,
            familiarity       REAL DEFAULT 0,
            trust             REAL DEFAULT 0,
            intimacy          REAL DEFAULT 0,
            stage             TEXT DEFAULT 'stranger',
            interaction_count INTEGER DEFAULT 0,
            positive_count    INTEGER DEFAULT 0,
            negative_count    INTEGER DEFAULT 0,
            last_interaction  TEXT,
            created_at        TEXT NOT NULL,
            updated_at        TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS user_user_relationships (
            relation_id   TEXT PRIMARY KEY,
            user_a        TEXT NOT NULL,
            user_b        TEXT NOT NULL,
            relation_type TEXT DEFAULT 'unknown',
            closeness     REAL DEFAULT 0,
            confidence    REAL DEFAULT 0,
            evidence      TEXT DEFAULT '',
            is_mutual     INTEGER DEFAULT 0,
            created_at    TEXT NOT NULL,
            updated_at    TEXT NOT NULL,
            UNIQUE(user_a, user_b)
        );
        CREATE INDEX IF NOT EXISTS idx_uu_a ON user_user_relationships(user_a);
        CREATE INDEX IF NOT EXISTS idx_uu_b ON user_user_relationships(user_b);
        
        CREATE TABLE IF NOT EXISTS relation_claims (
            claim_id         TEXT PRIMARY KEY,
            claimant_id      TEXT NOT NULL,
            target_id        TEXT NOT NULL,
            relation_type    TEXT NOT NULL,
            stated_closeness REAL DEFAULT 0.3,
            confidence       REAL DEFAULT 0.9,
            evidence         TEXT DEFAULT '',
            source           TEXT DEFAULT 'user_stated',
            created_at       TEXT NOT NULL,
            updated_at       TEXT NOT NULL,
            UNIQUE(claimant_id, target_id, source)
        );
        CREATE INDEX IF NOT EXISTS idx_rc_claimant ON relation_claims(claimant_id);
        CREATE INDEX IF NOT EXISTS idx_rc_target ON relation_claims(target_id);

        CREATE TABLE IF NOT EXISTS llm_traces (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            task_type      TEXT NOT NULL,
            model          TEXT NOT NULL,
            prompt         TEXT NOT NULL,
            response       TEXT NOT NULL,
            parsed_ok      INTEGER DEFAULT 1,
            prompt_version TEXT DEFAULT 'v1',
            message_id     TEXT DEFAULT '',
            created_at     TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS conversation_summaries (
            summary_id   TEXT PRIMARY KEY,
            room_id      TEXT NOT NULL,
            start_id     INTEGER NOT NULL,
            end_id       INTEGER NOT NULL,
            summary      TEXT NOT NULL,
            created_at   TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_conv_summary_room
            ON conversation_summaries(room_id, start_id, end_id);

    """)

    conn.execute(
        "INSERT OR IGNORE INTO users (user_id, name, first_seen_at, last_seen_at) "
        "VALUES ('ai_self', '渊鸢', ?, ?)",
        (_now(), _now()),
    )

    # 迁移：ai_behaviors 加 triggered_by
    try:
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(ai_behaviors)").fetchall()]
        if "triggered_by" not in cols:
            conn.execute("ALTER TABLE ai_behaviors ADD COLUMN triggered_by TEXT DEFAULT 'ai_self'")
            print("[Memory] 🔧 迁移：ai_behaviors 新增 triggered_by 列", flush=True)
    except Exception as e:
        print(f"[Memory] ⚠️ 迁移 triggered_by 失败: {e}", flush=True)

    # 迁移：为旧库补 expires_at 列
    try:
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(user_memories)").fetchall()]
        if "expires_at" not in cols:
            conn.execute("ALTER TABLE user_memories ADD COLUMN expires_at TEXT")
            print("[Memory] 🔧 迁移：user_memories 新增 expires_at 列", flush=True)
    except Exception as e:
        print(f"[Memory] ⚠️ 迁移 expires_at 失败: {e}", flush=True)

    # 迁移：为旧库补 user_user_relationships 的观察字段
    try:
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(user_user_relationships)").fetchall()]
        for col, ddl in [
            ("observed_sentiment", "ALTER TABLE user_user_relationships ADD COLUMN observed_sentiment REAL DEFAULT 0"),
            ("observed_mentions", "ALTER TABLE user_user_relationships ADD COLUMN observed_mentions INTEGER DEFAULT 0"),
        ]:
            if col not in cols:
                conn.execute(ddl)
                print(f"[Memory] 🔧 迁移：user_user_relationships 新增 {col} 列", flush=True)
    except Exception as e:
        print(f"[Memory] ⚠️ 迁移 user_user_relationships 失败: {e}", flush=True)

    # 迁移：user_memories 加 status 字段
    try:
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(user_memories)").fetchall()]
        if "status" not in cols:
            conn.execute(
                "ALTER TABLE user_memories ADD COLUMN status TEXT DEFAULT 'consolidated'"
            )
            print("[Memory] 🔧 迁移：user_memories 新增 status 列", flush=True)
        if "pending_new_id" not in cols:
            conn.execute(
                "ALTER TABLE user_memories ADD COLUMN pending_new_id TEXT DEFAULT NULL"
            )
            print("[Memory] 🔧 迁移：user_memories 新增 pending_new_id 列", flush=True)
    except Exception as e:
        print(f"[Memory] ⚠️ 迁移 status / pending_new_id 失败: {e}", flush=True)

    try:
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(user_memories)").fetchall()]
        for col, ddl in [
            ("superseded_by", "ALTER TABLE user_memories ADD COLUMN superseded_by TEXT"),
            ("supersede_reason", "ALTER TABLE user_memories ADD COLUMN supersede_reason TEXT"),
        ]:
            if col not in cols:
                conn.execute(ddl)
                print(f"[Memory] 🔧 迁移：user_memories 新增 {col} 列", flush=True)
    except Exception as e:
        print(f"[Memory] ⚠️ 迁移 supersede 字段失败: {e}", flush=True)

    # 迁移：llm_traces 加 message_id
    try:
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(llm_traces)").fetchall()]
        if "message_id" not in cols:
            conn.execute("ALTER TABLE llm_traces ADD COLUMN message_id TEXT DEFAULT ''")
            print("[Memory] 🔧 迁移：llm_traces 新增 message_id 列", flush=True)
    except Exception as e:
        print(f"[Memory] ⚠️ 迁移 llm_traces.message_id 失败: {e}", flush=True)

    # 迁移：conversation_history 加房间相关字段
    try:
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(conversation_history)").fetchall()]
        for col, ddl in [
            ("room_id", "ALTER TABLE conversation_history ADD COLUMN room_id TEXT DEFAULT ''"),
            ("is_addressed_to_ai", "ALTER TABLE conversation_history ADD COLUMN is_addressed_to_ai INTEGER DEFAULT 0"),
            ("utterance_type", "ALTER TABLE conversation_history ADD COLUMN utterance_type TEXT DEFAULT ''"),
            ("should_ai_respond", "ALTER TABLE conversation_history ADD COLUMN should_ai_respond INTEGER DEFAULT NULL"),
            ("summary", "ALTER TABLE conversation_history ADD COLUMN summary TEXT DEFAULT ''"),
            ("ai_responded", "ALTER TABLE conversation_history ADD COLUMN ai_responded INTEGER DEFAULT 0"),
        ]:
            if col not in cols:
                conn.execute(ddl)
                print(f"[Memory] 🔧 迁移：conversation_history 新增 {col} 列", flush=True)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_conv_room ON conversation_history(room_id, id)"
        )
    except Exception as e:
        print(f"[Memory] ⚠️ 迁移 conversation_history 失败: {e}", flush=True)

    # 迁移：conversation_summaries 加 expires_at
    try:
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(conversation_summaries)").fetchall()]
        if "expires_at" not in cols:
            conn.execute("ALTER TABLE conversation_summaries ADD COLUMN expires_at TEXT")
            print("[Memory] 🔧 迁移：conversation_summaries 新增 expires_at 列", flush=True)
    except Exception as e:
        print(f"[Memory] ⚠️ 迁移 conversation_summaries 失败: {e}", flush=True)

    # 迁移：给老的 conversation_summaries 补 expires_at（created_at + 1 天）
    try:
        conn.execute(
            "UPDATE conversation_summaries "
            "SET expires_at = datetime(created_at, '+1 day') "
            "WHERE expires_at IS NULL"
        )
        conn.commit()
    except Exception as e:
        print(f"[Memory] ⚠️ 迁移 summaries expires_at 失败: {e}", flush=True)

    # 迁移：user_memories 加 proactive_reminded_at / advance_minutes
    try:
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(user_memories)").fetchall()]
        for col, ddl in [
            ("proactive_reminded_at", "ALTER TABLE user_memories ADD COLUMN proactive_reminded_at TEXT"),
            ("advance_minutes", "ALTER TABLE user_memories ADD COLUMN advance_minutes INTEGER DEFAULT 0"),
        ]:
            if col not in cols:
                conn.execute(ddl)
                print(f"[Memory] 🔧 迁移：user_memories 新增 {col} 列", flush=True)
    except Exception as e:
        print(f"[Memory] ⚠️ 迁移 proactive 字段失败: {e}", flush=True)  

    # 迁移：user_memories 加 is_reminder（区分"提醒任务"和"普通 event"）
    try:
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(user_memories)").fetchall()]
        if "is_reminder" not in cols:
            conn.execute("ALTER TABLE user_memories ADD COLUMN is_reminder INTEGER DEFAULT 0")
            print("[Memory] 🔧 迁移：user_memories 新增 is_reminder 列", flush=True)
    except Exception as e:
        print(f"[Memory] ⚠️ 迁移 is_reminder 失败: {e}", flush=True)     

    # 初始化默认房间（第一个角色初次对话直接进入）
    conn.execute(
        "INSERT OR IGNORE INTO rooms "
        "(room_id, room_name, owner_user_id, status, created_at, last_active_at) "
        "VALUES ('room_default', '渊鸢的房间', 'ai_self', 'active', ?, ?)",
        (_now(), _now()),
    )

    conn.commit()

def _now() -> str:
    return datetime.now().isoformat()

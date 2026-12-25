"""memory 数据库层 —— 拆分后的子模块。保持 `from memory import database` 调用不变。"""

from ._core import DB_PATH, get_conn, _now
from .users import get_or_create_user
from .memories import (
    insert_user_memory, get_user_memory, touch_user_memory,
    list_user_memories, get_core_memories, reinforce_user_memory,
    purge_expired_memories, update_memory_content, mark_superseded,
    mark_pending_consolidate, set_status, list_pending_consolidate,
    list_active_user_memories,
    insert_reflection, list_reflections, decay_reflection,
    reinforce_reflection, update_reflection_content,
    insert_behavior, list_behaviors,
)
from .rooms import (
    get_or_create_default_room, create_room, get_room,
    list_active_rooms, touch_room, join_room, leave_room, touch_member,
    list_active_members, get_user_current_room, load_room_context,
    list_pending_respond, get_conversation, mark_conv_responded,
    mark_pending_responded, purge_expired_summaries,
    list_due_reminders, mark_reminder_sent, get_next_reminder_trigger_time,
)
from .conversations import (
    append_conversation, load_conversation, load_conversation_by_user,
    load_recent_conversations, purge_old_conversations,
)
from .feedback import (
    insert_feedback, insert_llm_trace, get_feedback_stats, export_feedback_jsonl,
)
from .workspace import (
    insert_workspace_topic, get_workspace_topic, list_active_topics,
    touch_workspace_topic, update_topic_summary, archive_workspace_topic,
    reactivate_workspace_topic, list_stale_topics,
    insert_workspace_item, get_workspace_item, list_workspace_items,
    touch_workspace_item,
)
from .relationships import (
    get_or_create_ai_user_relationship, get_ai_user_relationship,
    update_ai_user_relationship, get_user_user_relationship,
    upsert_user_user_relationship, list_user_relations,
    invalidate_user_user_relationship, upsert_relation_claim,
    get_relation_claim, delete_relation_claims,
    update_observed_sentiment, get_observed,
)

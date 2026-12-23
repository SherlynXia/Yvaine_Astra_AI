# backend/memory/extractor.py
"""从对话中提取记忆：权重预筛 → LLM 判断/转述 → 验证 → 分流写入 user_memories / ai_behaviors"""

import asyncio
import json
import re
from datetime import date, datetime
from . import database, vector_store, workspace, relationship
from llm.base import LLMProvider
from .name_match import match_names_in_text
from .time_parser import parse_time_hint, parse_advance_hint

# ========== 权重表 ==========
POSITIVE_WEIGHTS = {
    "我叫": 5, "我是": 5, "我喜欢": 5, "我不喜欢": 5, "我讨厌": 5,
    "记住": 5, "别忘": 5, "重要": 4,
    "我的": 3, "习惯": 3, "擅长": 3, "在学": 3, "在做": 3, "在写": 3,
    "今天": 1, "昨天": 1, "完成了": 2, "失败了": 2, "发生了": 2, "明天": 1,
    "朋友": 2, "同事": 2, "家人": 2,
    "累": 2, "开心": 2, "难过": 2, "烦": 2, "压力": 2,
    "焦虑": 2, "困": 2, "生气": 2, "高兴": 2, "郁闷": 2,
}

NEGATIVE_WEIGHTS = {
    "你好": -3, "您好": -3, "在吗": -3, "在不在": -3, "嗨": -3,
    "谢谢": -2, "多谢": -2, "感谢": -2,
    "再见": -3, "拜拜": -3,
    "嗯": -1, "哦": -1, "啊": -1, "呢": -1,
}

STRONG_TRIGGERS = {"我叫", "我是", "我喜欢", "我不喜欢", "我讨厌", "记住", "别忘", "提醒我", "记得提醒"}

_NEGATIVE_WORDS = ("烦", "讨厌", "别", "不想", "滚", "闭嘴")

SELF_REFLECT_TRIGGERS = [
    "你太", "你有点", "别这么", "不是这个", "答非所问",
    "不对", "错了", "重来", "换个说法",
    "这样很好", "我喜欢你", "你说得对", "说得不错", "不错",
    "算了", "不说了", "无语", "不想聊了",
    "我是说", "我的意思是", "你理解错",
]

# 疑问词：出现即视为“在问问题”，不是“在说自己的事”
_QUESTION_WORDS = [
    "什么", "怎么", "为什么", "哪", "谁", "如何", "多少", "几",
    "是不是", "能不能", "可不可以", "有没有", "对不对", "好不好",
    "干嘛", "干啥", "吗", "嘛", "呢", "呀", "了嘛", "了没",
]

# 祈使/任务词：命中说明是"让 AI 做事"，不是纯询问
_IMPERATIVE_WORDS = [
    "和她说", "和他说", "转告", "告诉她", "告诉他", "跟她说", "跟他说",
    "记得", "别忘了", "提醒", "告诉我", "回我", "收尾", "处理", "安排",
]

THRESHOLD_SKIP = 1.0
THRESHOLD_STRONG = 4.0
MAX_MEMORIES_PER_DAY = 20


# ========== Prompt ==========
_SPEC_CORE = """
输出严格 JSON 数组，元素字段：
action(add|invalidate|update), memory_layer(user|workspace), type(fact|event|emotion),
content(一句话描述), subject_name(见【subject_name 判定】),
is_reminder(true/false，仅 type=event 时有意义，见【is_reminder 判定】),
evidence(原话片段), target_memory_id(invalidate/update 时填), importance(0-1),
expires_at_hint(event 时有时间表达才填，原样提取:"12月12日"/"明天"/"下周三"/"月底"；条件待办（"等X来了问X"）填"7天后"兜底，避免永久；其他 event 没有时间表达填 null),
advance_hint(用户明确说"提前X分钟/小时/天提醒"时填原样"提前30分钟"/"提前1小时"/"提前一天"；没说提前量填 null),
item_type(workspace 时填:setting/character/plot/idea/draft),
topic_hint(15字内), relation_info(声明关系时填), mentioned_relations(提到已知用户且有情感时填)

【subject_name 判定】
- 默认：subject_name = 当前说话人的名字（关于说话人的事实/事件/情绪）
- AI 自己的事 → "渊鸢"
- **提醒类例外**：说话人说"提醒 X 做 Y"/"通知 X"/"告诉 X"/"叫 X"/"让 X" → subject_name = X（被提醒/被通知的对象）
- **条件待办例外**："等 X 来了问 X" → subject_name = 当前说话人

【is_reminder 判定】（仅 type=event 时填写，其他类型填 false）
- true：用户明确要求 AI 在某个时间点**主动提醒/通知某人**（"提醒我开会"、"10点提醒凛看进程表"、"通知夏凛今晚交周报"）
- false：普通的事件陈述（"夏凛今天下午要去开会"、"我明天出差"、"昨晚打游戏到12点"）
- 关键区别：有没有"让 AI 去说一声"的意图。有 → true；只是陈述/记录 → false

【content 表述】
- content 描述的是 subject_name 对应的人要做什么/发生了什么
- 提醒类（is_reminder=true）：写 "X 要在{时间}{做什么}"，不要写 "我（渊鸢）要提醒 X"（主语混乱）
- 普通 event（is_reminder=false）：正常描述

【memory_layer】
- user：关于人的稳定信息（身份/喜好/目标/情绪/明确要求记住的）
- workspace：当前创作/讨论的素材/设定/情节/角色/临时想法
- 拿不准 → workspace
- 判断：3个月后仍成立且关于人 → user；只在这个项目里成立 → workspace
- 寒暄、提问 → 不输出
- 但“提醒我 X”“安排 X”“X 点要做什么”这类**事件性请求**要提取为 event，expires_at_hint 填时间表达

【type】（仅 user）：fact 稳定属性 | event 有时间性 | emotion 当下情绪(imp 0.4-0.6)

【scope】private 本人隐私（情绪/敏感经历/第三方私密）/ shared 场景内可见（爱好/公开身份/关系）

【action】add 新内容 / invalidate 明确否定旧记忆 / update 修正旧记忆的任何字段——内容、时间、类型。target_memory_id 从【已有记忆】里选

【不输出】
- 关于记忆系统/日志/数据库本身的**陈述性**对话（"你没记录下"、"日志里没有"、"记忆错了"），但如果同时包含说话人的情绪/态度（"我很失望"、"谢谢你记得"），提取情绪部分（subject_name=说话人）

【说话人对谁说】
- 对 AI 说：提取说话人（"我"）的事实，subject_name 是说话人
- 对某个用户说（如"夏凛对凛说"）：提取说话人关于对方的事实（"你明天出差"→ 凛明天出差，subject_name 是对方），scope 一律 shared
- 对所有人说 / 未明确指向：只提取说话人自己的明确事实，不提取"你/他/她"指代的内容

【type=emotion】
- content 必须描述 **subject_name 对应的那个人的情绪状态**
- 不要写"我（渊鸢）做了 X 让 Y 开心"，要写"Y 因为 X 而开心"
- 主语 = subject_name（就是谁的情绪），不是 AI

"""

_SPEC_RELATION = """
【relation_info 判定】（仅用户明确声明关系时填，否则 null）
- action：add（首次声明）/ update（修正）/ invalidate（解除）
- relation_type：friend / family / colleague / partner / rival（invalidate 填 unknown）
- confidence：明确声明 0.9，转述 0.7，模糊 <0.5 不写
- closeness：0-0.2 泛泛 / 0.2-0.5 普通朋友同事 / 0.5-0.8 好朋友 / 0.8-1.0 至交家人；没说强度填 0.3
- evidence 必须原样出现在用户原话中
- 示例：用户「夏凛是我朋友」→ "relation_info": {{"action":"add","target_name":"夏凛","relation_type":"friend","confidence":0.9,"closeness":0.4,"evidence":"夏凛是我朋友"}}

【mentioned_relations 判定】（仅提到已知用户且有情感倾向时填，否则 []）
- 格式：[{{"name":"名字","sentiment":-1.0到1.0}}]
- 正面 0.5-1.0，负面 -1.0 到 -0.5，中性不填
- 示例：用户「夏凛今天带我去吃好吃的」→ "mentioned_relations": [{{"name":"夏凛","sentiment":0.8}}]
"""

_COMMON_CONTEXT = """
【当前时间】{current_time}

【当前说话人】
名字：{current_user_name}
（"我"指的就是这个人）

【已知的其他用户】
{known_users}

【说话人对谁说】
{addressed_to_desc}

【已有记忆（可能为空）】
{existing_memories}

【用户说的话】
{user_message}
"""

STRONG_PROMPT = """用户这句话明确包含值得长期记住的内容。你的任务是把它**归一化转述**成记忆条目，不需要判断"值不值得记"。

""" + _COMMON_CONTEXT + """
{output_spec}

【本模式要求】
- 直接转述用户明确表达的事实
- “提醒我 X”“X 点要做什么”是 event，expires_at_hint 填时间表达
- memory_layer 由内容性质决定：关于人本身的稳定属性 → user；当前话题素材 → workspace
- evidence 必须原样出现在用户原话中
- 确实无法提取任何明确事实时，才输出 []

JSON："""


NORMAL_PROMPT = """从用户说的话中判断：是否包含值得**长期记住**的信息？值得才提取。

""" + _COMMON_CONTEXT + """
{output_spec}

【什么不输出（输出 []）】
- 寒暄、问候、客套话
- 用户对 AI 的知识性提问
- 一次性、没有长期价值的信息
- 你自己对这次对话的即时反应

【什么一定要输出】
- 用户要求提醒/安排某件事（"3点提醒我开会" → event, expires_at_hint="今天下午3点"）
- 用户陈述自己的计划或安排（"我下午要去开会" → event）
- 用户表达偏好、身份、关系、情绪

**宁可少记，不要多记。** 不确定时输出 []。

JSON："""


_SELF_REFLECT_PROMPT = """你是渊鸢，一个 AI 旅伴。下面是刚才的对话：

用户（{user_name}）：{user_message}
你刚才的回复：{ai_reply}

用户这句话里包含对你回复的评价或反馈。

请从**你自己的角度**反思：
1. 你刚才的回复哪里好/哪里不好？
2. 用户不满意/满意的是什么？
3. 以后遇到类似情况，你应该怎么调整？

【输出格式】
严格 JSON 数组，0-1 条：
[{{"content": "行为经验（第一人称，40字以内，必须包含'以后'或'下次'）", "importance": 0.6-0.9}}]

【示例】
- 用户说"你太冷淡了"，你刚才回"嗯。" → [{{"content": "主人觉得'嗯'太冷淡。以后简短回应时要加一句关心", "importance": 0.8}}]
- 用户说"这样很好"，你刚才回"我陪你走" → [{{"content": "主人喜欢'我陪你走'这种陪伴式表达。以后可以多用", "importance": 0.7}}]

【什么时候输出 []】
- 用户的话不是对 AI 的评价
- 你无法判断用户满意还是不满意

JSON："""

_SELF_REVIEW_PROMPT = """你是渊鸢，一个 AI 旅伴。下面是最近几轮你和「{user_name}」的对话：

{recent_dialogue}

请回看你自己的**回复部分**，从你自己的角度判断：
1. 哪几句你觉得说得好？为什么好？
2. 哪几句你觉得可以说得更好？
3. 你观察到自己的说话方式有什么倾向？

【输出格式】
严格 JSON 数组，0-2 条：
[{{"content": "对自己的认识和改进方向（第一人称，必须包含'以后'或'下次'）", "importance": 0.5-0.8}}]

【什么时候输出 []】
- 这几轮对话很平淡
- 你觉得自己表现正常

JSON："""

_MERGE_PROMPT = """下面两条记忆说的是同一件事，请合并成一句。

旧：{old}
新：{new}

要求：
- 保留所有关键信息（时间、人物、细节、数字）
- 去掉重复和冗余表述
- 30 字以内
- 直接输出合并后的句子，不要解释、不要引号、不要前缀

合并结果："""


# ========== 预筛 ==========
def _score_message(text: str) -> float:
    t = text.strip()
    score = 0.0
    if len(t) >= 8:
        score += 1.0
    elif len(t) < 4:
        score -= 2.0
    if t.endswith(("？", "?")):
        score -= 1.0
    else:
        score += 1.0
    if re.search(r"(?<!们)我(?!们)", t):
        score += 1.0
    for word, w in POSITIVE_WEIGHTS.items():
        if word in t:
            score += w
    for word, w in NEGATIVE_WEIGHTS.items():
        if word in t:
            score += w
    return score


META_PATTERNS = [
    "测试", "随便", "起个头", "试试",
    "说说", "讲讲", "聊了什么", "聊过什么", "聊过啥",
]

_EMOTION_WORDS = [
    "累", "开心", "难过", "烦", "压力", "焦虑", "困", "生气",
    "高兴", "郁闷", "失落", "兴奋",
]


def _should_extract(text: str) -> tuple[bool, bool]:
    t = text.strip()
    if not t or not re.search(r"[\w\u4e00-\u9fff]", t):
        return False, False

    has_self = bool(re.search(r"(?<!们)我(?!们)", t))
    has_strong = any(w in t for w in STRONG_TRIGGERS)
    has_emotion = any(w in t for w in _EMOTION_WORDS)
    has_meta = any(p in t for p in META_PATTERNS)
    has_question = any(w in t for w in _QUESTION_WORDS)
    has_imperative = any(w in t for w in _IMPERATIVE_WORDS)

    # 元对话/指令类：含元模式，且没有任何个人信息信号 → 跳过
    if has_meta and not has_self and not has_strong and not has_emotion:
        print(f"[Memory] ⏭️ 元对话/指令类，跳过 | {t[:30]}", flush=True)
        return False, False

    # 纯询问：含疑问词，且不含"我"、不含强触发词、不含情绪词、不含祈使词 → 跳过
    if has_question and not has_self and not has_strong and not has_emotion and not has_imperative:
        print(f"[Memory] ⏭️ 纯询问，跳过 | {t[:30]}", flush=True)
        return False, False

    score = _score_message(t)
    strong = has_strong or score >= THRESHOLD_STRONG
    print(f"[Memory] 🔍 score={score:.1f} strong={strong}", flush=True)
    if score < THRESHOLD_SKIP:
        print(f"[Memory] ⏭️ 低于阈值 {THRESHOLD_SKIP}，跳过", flush=True)
        return False, False
    return True, strong


def _should_reflect_self(user_message: str) -> bool:
    return any(t in user_message for t in SELF_REFLECT_TRIGGERS)


# ========== 工具 ==========
def _parse_json_array(text: str) -> list:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    start = text.find("[")
    if start < 0:
        print(f"[Memory] ❌ 未找到 JSON 数组，LLM 原始输出: {text[:200]}", flush=True)
        return []

    # 先尝试完整解析
    end = text.rfind("]")
    if end >= 0:
        try:
            return json.loads(text[start:end + 1])
        except json.JSONDecodeError as e:
            print(f"[Memory] ❌ 完整解析失败: {e}，尝试截断补全", flush=True)

    # 截断补全：从后往前找最后一个完整的 }，配 ]
    fragment = text[start:]
    last_brace = fragment.rfind("}")
    while last_brace > 0:
        candidate = fragment[:last_brace + 1] + "]"
        try:
            result = json.loads(candidate)
            print(f"[Memory] ⚠️ JSON 截断，保留前 {len(result)} 条", flush=True)
            return result
        except json.JSONDecodeError:
            last_brace = fragment.rfind("}", 0, last_brace)

    print(f"[Memory] ❌ JSON 无法补全，LLM 原始输出: {text[start:][:200]}", flush=True)
    return []

# async def _llm_merge(provider: LLMProvider, old_content: str, new_content: str) -> str | None:
#     """LLM 重写合并。失败返回 None，调用方降级为追加。"""
#     try:
#         raw = await provider.chat(
#             [{"role": "user", "content": _MERGE_PROMPT.format(old=old_content, new=new_content)}],
#             temperature=0.2,
#         )
#         merged = (raw or "").strip().strip('"').strip("「」").strip()
#         if not merged or len(merged) < 5:
#             return None
#         return merged[:120]
#     except Exception as e:
#         print(f"[Memory] ⚠️ LLM 合并失败: {e}", flush=True)
#         return None

async def _llm_consolidate(
    provider: LLMProvider,
    old_contents: list[str],
    new_content: str,
) -> str | None:
    """多条相近旧记忆 + 新记忆 → 一条综合记忆。失败返回 None。"""
    if not old_contents:
        return None
    old_text = "\n".join(f"- {c}" for c in old_contents)
    prompt = (
        "下面几条记忆说的是相近的事，请合并成一条。\n"
        "要求：保留所有关键信息（时间、人物、细节、数字），去掉重复，30字以内，"
        "直接输出合并后的句子，不要解释、不要引号、不要前缀。\n\n"
        f"旧记忆：\n{old_text}\n\n新内容：{new_content}\n\n合并结果："
    )
    try:
        raw = await provider.chat(
            [{"role": "user", "content": prompt}], temperature=0.2, max_tokens=300
        )
        merged = (raw or "").strip().strip('"').strip("「」").strip()

        try:
            database.insert_llm_trace(
                task_type="summarize",
                model=type(provider).__name__,
                prompt=prompt,
                response=raw or "",
                parsed_ok=1 if merged and len(merged) >= 5 else 0,
                prompt_version="v1",
                message_id="",
            )
        except Exception as e:
            print(f"[Trace] ⚠️ summarize 埋点失败: {e}", flush=True)

        if not merged or len(merged) < 5:
            return None
        return merged[:120]
    except Exception as e:
        print(f"[Memory] ⚠️ 多条整合 LLM 失败: {e}", flush=True)
        return None


def _daily_count(user_id: str) -> int:
    from datetime import timedelta
    conn = database.get_conn()
    today_start = date.today().isoformat()
    tomorrow_start = (date.today() + timedelta(days=1)).isoformat()
    row = conn.execute(
        "SELECT COUNT(*) FROM user_memories "
        "WHERE user_id = ? AND created_at >= ? AND created_at < ?",
        (user_id, today_start, tomorrow_start),
    ).fetchone()
    return row[0] if row else 0



def _adjust_importance(mem_type: str, llm_imp: float, strong: bool) -> float:
    caps = {"emotion": 0.6, "event": 0.8, "fact": 0.95}
    imp = min(llm_imp, caps.get(mem_type, 0.8))
    if strong:
        imp = max(imp, 0.6)
    return max(imp, 0.4)


def _maybe_update_user_name(user_id: str, content: str):
    patterns = [
        r"用户叫\s*([^\s，。,.!！?？]{1,20})",
        r"用户的?名字?叫\s*([^\s，。,.!！?？]{1,20})",
        r"用户的?昵称是\s*([^\s，。,.!！?？]{1,20})",
        r"用户名为\s*([^\s，。,.!！?？]{1,20})",
    ]
    new_name = ""
    for pat in patterns:
        m = re.search(pat, content)
        if m:
            new_name = m.group(1).strip()
            break
    if not new_name or len(new_name) < 2:
        return
    conn = database.get_conn()
    row = conn.execute("SELECT name FROM users WHERE user_id = ?", (user_id,)).fetchone()
    old_name = row["name"] if row else ""
    if old_name and len(old_name) > 2 and not old_name.startswith("user_"):
        if old_name != new_name:
            print(f"[Memory] ℹ️ 用户名已存在: {old_name}，跳过更新为 {new_name}", flush=True)
        return
    conn.execute("UPDATE users SET name = ? WHERE user_id = ?", (new_name, user_id))
    conn.commit()
    print(f"[Memory] 📝 更新用户名: {old_name!r} → {new_name!r}", flush=True)


# ========== 被动反思（写 ai_behaviors） ==========
async def reflect_on_self(provider: LLMProvider, user_id: str, user_name: str, user_message: str, ai_reply: str):
    if not _should_reflect_self(user_message) or not ai_reply:
        return
    print(f"[Memory] 🪞 触发被动反思", flush=True)
    prompt = _SELF_REFLECT_PROMPT.format(user_name=user_name, user_message=user_message, ai_reply=ai_reply[:300])
    try:
        raw = await provider.chat([{"role": "user", "content": prompt}], temperature=0.4, max_tokens=500)
        print(f"[Memory] 🪞 反思 LLM 返回: {raw[:300]!r}", flush=True)
    except Exception as e:
        print(f"[Memory] ⚠️ 被动反思失败: {e}", flush=True)
        return
    if not raw or not raw.strip():
        return
    items = _parse_json_array(raw)
    if not items:
        return
    for item in items[:1]:
        if not isinstance(item, dict):
            continue
        content = str(item.get("content", "")).strip()
        if not content or len(content) < 8:
            continue
        if "以后" not in content and "下次" not in content:
            print(f"[Memory] ⏭️ 跳过: 行为经验缺少'以后/下次' | {content}", flush=True)
            continue
        try:
            imp = float(item.get("importance", 0.7))
        except (TypeError, ValueError):
            imp = 0.7
        imp = max(0.6, min(0.9, imp))
        similar = vector_store.query_behaviors(content, top_k=1)
        if similar and similar[0]["distance"] < 0.15:
            print(f"[Memory] ⏭️ 行为经验重复，跳过", flush=True)
            continue
        bid = database.insert_behavior("ai_self", content, imp, source="user_feedback", triggered_by=user_id)
        vector_store.add_behavior(bid, content, source="user_feedback")
        print(f"[Memory] 🪞 行为经验: imp={imp:.2f} | {content}", flush=True)


# ========== 主动回看（写 ai_behaviors） ==========
async def self_review(provider: LLMProvider, user_id: str, user_name: str, recent_dialogue: list[dict]):
    if not recent_dialogue or len(recent_dialogue) < 12:
        return
    dialogue_text = "\n".join(
        f"{'用户' if m['role'] == 'user' else '你'}：{m['content']}" for m in recent_dialogue[-12:]
    )
    prompt = _SELF_REVIEW_PROMPT.format(user_name=user_name, recent_dialogue=dialogue_text)
    print(f"[Memory] 🔍 主动回看...", flush=True)
    try:
        raw = await provider.chat([{"role": "user", "content": prompt}], temperature=0.5, max_tokens=500)
        print(f"[Memory] 🔍 回看 LLM 返回: {raw[:300]!r}", flush=True)
    except Exception as e:
        print(f"[Memory] ⚠️ 主动回看失败: {e}", flush=True)
        return
    if not raw or not raw.strip():
        return
    items = _parse_json_array(raw)
    if not items:
        return
    saved = 0
    for item in items[:2]:
        if not isinstance(item, dict):
            continue
        content = str(item.get("content", "")).strip()
        if not content or len(content) < 8:
            continue
        if "以后" not in content and "下次" not in content:
            continue
        try:
            imp = float(item.get("importance", 0.6))
        except (TypeError, ValueError):
            imp = 0.6
        imp = max(0.5, min(0.8, imp))
        similar = vector_store.query_behaviors(content, top_k=1)
        if similar and similar[0]["distance"] < 0.15:
            continue
        bid = database.insert_behavior("ai_self", content, imp, source="self_review", triggered_by=user_id)
        vector_store.add_behavior(bid, content, source="self_review")
        saved += 1
        print(f"[Memory] 🔍 自我认识: imp={imp:.2f} | {content}", flush=True)
    print(f"[Memory] ✅ 回看新增 {saved} 条", flush=True)


# ========== 主函数（事实提取，写 user_memories） ==========
async def extract_and_store(
    provider: LLMProvider,
    user_id: str,
    user_message: str,
    ai_reply: str = "",
    message_id: str = "",
    addressed_to: str = "to_ai",
    target_user_id: str = "",
):
    """user_id 现在是 speaker_id 语义（谁说的）"""
    speaker_id = user_id
    print(f"[Memory] 🔍 extract_and_store 被调用", flush=True)

    should, strong = _should_extract(user_message)
    if not should:
        return

    if _daily_count(user_id) >= MAX_MEMORIES_PER_DAY:
        print(f"[Memory] ⏭️ 今日已达上限 {MAX_MEMORIES_PER_DAY} 条，跳过", flush=True)
        return

    current_user = database.get_or_create_user(user_id)
    current_user_name = current_user.get("name") or "主人"

    conn = database.get_conn()
    known = conn.execute("SELECT user_id, name FROM users WHERE name IS NOT NULL AND name != ''").fetchall()
    known_users_text = "、".join(r["name"] for r in known if r["user_id"] != user_id) or "（无）"
    name_to_id = {r["name"]: r["user_id"] for r in known}
    name_to_id[current_user_name] = user_id
    name_to_id_inv = {v: k for k, v in name_to_id.items()}
    # 构建 relation spec 触发用的名字列表：排除 AI 自己和当前用户
    relation_trigger_names = [
        n for n, uid in name_to_id.items()
        if n and uid != user_id and uid != "ai_self"
    ]

    # 每轮检索相似旧记忆，给 LLM 判断 ADD / UPDATE / RECONCILE 提供依据
    existing_text = ""
    candidates = vector_store.query_user_memories(
        user_message,
        where={"$and": [{"subject_id": user_id}, {"scope": "private"}]},
        top_k=3,
    )
    lines = []
    for c in candidates:
        if c["distance"] >= 0.6:
            continue
        meta = database.get_user_memory(c["memory_id"])
        expires = meta.get("expires_at") if meta else None
        line = f"[{c['memory_id']}] {c['content']}"
        if expires:
            line += f"（到期: {expires[:10]}）"
        lines.append(line)
    existing_text = "\n".join(lines)
    if lines:
        print(f"[Memory] 🔍 检索到 {len(lines)} 条相关旧记忆", flush=True)

    output_spec = _SPEC_CORE
    matched_names = match_names_in_text(user_message, relation_trigger_names)
    if matched_names:
        output_spec += _SPEC_RELATION
        print(f"[Memory] 📎 注入 relation spec（命中人名: {matched_names}）", flush=True)

    if addressed_to == "to_ai":
        addressed_to_desc = "对 AI（渊鸢）说"
    elif addressed_to == "to_user" and target_user_id:
        target_name = name_to_id_inv.get(target_user_id, "某人")
        addressed_to_desc = f"对「{target_name}」说"
    elif addressed_to == "to_all":
        addressed_to_desc = "对房间里所有人说"
    else:
        addressed_to_desc = "未明确指向"

    template = STRONG_PROMPT if strong else NORMAL_PROMPT
    prompt = template.format(
        current_user_name=current_user_name,
        known_users=known_users_text,
        existing_memories=existing_text or "（无）",
        user_message=user_message,
        output_spec=output_spec,
        addressed_to_desc=addressed_to_desc,
        current_time=datetime.now().strftime("%Y-%m-%d %H:%M，周" + "一二三四五六日"[datetime.now().weekday()]),
    )

    # 临时加在 extract_and_store 的 prompt 拼装之后
    print(f"[Memory] 📏 prompt 长度: {len(prompt)} 字", flush=True)
    if existing_text:
        print(f"[Memory] 📏 existing_memories: {len(existing_text)} 字", flush=True)
    print(f"[Memory] 📏 spec 长度: {len(output_spec)} 字", flush=True)

    print(f"[Memory] 🤖 调用 LLM（{'strong' if strong else 'normal'} 模式）...", flush=True)
    raw = ""
    for attempt in range(3):
        try:
            raw = await provider.chat(
                [{"role": "user", "content": prompt}],
                temperature=0.3,
                max_tokens=1500,
            )
        except Exception as e:
            print(f"[Memory] ⚠️ 提取调用失败（第 {attempt+1} 次）: {e}", flush=True)
            raw = ""
        if raw and raw.strip():
            break
        if attempt < 2:
            print(f"[Memory] 🔄 LLM 返回空（第 {attempt+1} 次），1.5s 后重试", flush=True)
            await asyncio.sleep(1.5)

    print(f"[Memory] 🤖 LLM 返回: {raw[:400]!r}", flush=True)

    if not raw or not raw.strip():
        print(f"[Memory] ❌ 3 次重试仍返回空，跳过本条", flush=True)
        return

    items = _parse_json_array(raw)

    # 埋点：存原始 prompt/response，供记忆提取模型训练
    try:
        database.insert_llm_trace(
            task_type="extract",
            model=type(provider).__name__,
            prompt=prompt,
            response=raw,
            parsed_ok=1 if items else 0,
            prompt_version="v3",
            message_id=message_id,
        )
    except Exception as e:
        print(f"[Trace] ⚠️ 写入失败: {e}", flush=True)

    if not items:
        print(f"[Memory] ⏭️ LLM 判断无值得记的内容", flush=True)
        return

    saved = 0
    saved_ws = 0
    for item in items:
        if not isinstance(item, dict):
            continue

        action = str(item.get("action", "add")).strip()
        content = str(item.get("content", "")).strip()
        mem_type = str(item.get("type", "fact")).strip()
        evidence = str(item.get("evidence", "")).strip()
        target_id = str(item.get("target_memory_id", "")).strip()
        subject_name = str(item.get("subject_name", "")).strip()
        scope = str(item.get("scope", "private")).strip()
        memory_layer = str(item.get("memory_layer", "user")).strip()

        try:
            llm_imp = float(item.get("importance", 0.5))
        except (TypeError, ValueError):
            llm_imp = 0.5

        print(
            f"[Memory] 🔍 候选: layer={memory_layer} action={action} subject={subject_name!r} "
            f"scope={scope} type={mem_type} content={content}",
            flush=True,
        )

        if not content or len(content) < 3:
            continue
        if not evidence or evidence not in user_message:
            print(f"[Memory] ⏭️ 跳过: evidence 不在用户原话中", flush=True)
            continue

        # 兜底：LLM 打了「（话题素材）」前缀 → 强制分流到 workspace，并去掉前缀
        if content.startswith("（话题素材）"):
            memory_layer = "workspace"
            content = content[len("（话题素材）"):].strip()
            if not content:
                continue
            print(f"[Memory] 🔀 前缀识别为话题素材，改走 workspace", flush=True)

        # ===== 分流：workspace 走独立路径 =====
        if memory_layer not in ("user", "workspace"):
            memory_layer = "user"
        # strong 模式不再强制转 user：由 LLM 按内容性质判定
        # 用户说"记住"的话题素材应该进 workspace，不污染长期记忆

        # ===== 提醒类 event 前置判定（必须在 workspace 分流之前） =====
        is_reminder = 0
        if mem_type == "event":
            raw_ir = item.get("is_reminder")
            llm_is_reminder = 0
            if isinstance(raw_ir, bool):
                llm_is_reminder = 1 if raw_ir else 0
            elif isinstance(raw_ir, str):
                llm_is_reminder = 1 if raw_ir.strip().lower() in ("true", "1", "yes") else 0
            elif isinstance(raw_ir, (int, float)):
                llm_is_reminder = 1 if raw_ir else 0

            reminder_keywords = ("提醒", "通知", "叫她", "叫他", "喊", "记得")
            keyword_hit = (
                any(w in user_message for w in reminder_keywords)
                or any(w in content for w in reminder_keywords)
            )

            if keyword_hit or llm_is_reminder:
                is_reminder = 1
                print(f"[Memory] 🔔 识别为提醒任务（keyword={keyword_hit} llm={llm_is_reminder}）", flush=True)
                # 提醒任务是待办，不是创作素材 → 强制走 user_memories
                if memory_layer == "workspace":
                    print(f"[Memory] 🔀 提醒类强制从 workspace 改走 user_memories", flush=True)
                    memory_layer = "user"
                # 提醒任务本质是房间内的公开约定（A 让 AI 提醒 B）→ scope 强制 shared
                # 否则 subject_id（被提醒人 B）!= user_id（说话人 A）会被"别人的私密记忆"过滤拦掉
                if scope == "private":
                    print(f"[Memory] 🔀 提醒类 scope 强制 private→shared", flush=True)
                    scope = "shared"

        if memory_layer == "workspace":
            item_type = str(item.get("item_type", "setting")).strip()
            if item_type not in ("setting", "character", "plot", "idea", "draft"):
                item_type = "setting"
            topic_hint = str(item.get("topic_hint", "")).strip()
            try:
                iid = await workspace.record_item(
                    provider, user_id, content, item_type, topic_hint
                )
                if iid:
                    saved_ws += 1
            except Exception as e:
                print(f"[Memory] ⚠️ workspace 写入失败: {e}", flush=True)
            continue

        # 关系信息（独立于记忆写入，无论这条记忆最终是否入库都记录关系）
        relation_info = item.get("relation_info")
        if relation_info and isinstance(relation_info, dict):
            rel_evidence = str(relation_info.get("evidence", "")).strip()
            if not rel_evidence or rel_evidence not in user_message:
                print(f"[Memory] ⏭️ 关系证据不在原话中，跳过", flush=True)
            else:
                rel_action = str(relation_info.get("action", "add")).strip()
                try:
                    if rel_action == "invalidate":
                        target_name = str(relation_info.get("target_name", "")).strip()
                        conn2 = database.get_conn()
                        trow = conn2.execute(
                            "SELECT user_id FROM users WHERE name = ?", (target_name,)
                        ).fetchone()
                        if trow:
                            n = database.invalidate_user_user_relationship(
                                user_id, trow["user_id"]
                            )
                            print(
                                f"[Relation] 🗑️ 解除关系: {user_id[:8]} ✕ {target_name} ({n} 条)",
                                flush=True,
                            )
                        else:
                            print(f"[Relation] ⏭️ 解除失败，目标用户不存在: {target_name}", flush=True)
                    else:
                        # add / update：update 时强制覆盖类型
                        relation_info["_allow_overwrite"] = (rel_action == "update")
                        relationship.update_from_relation_info(user_id, relation_info)
                except Exception as e:
                    print(f"[Memory] ⚠️ 关系写入失败: {e}", flush=True)

        # AI 观察：用户对某人的情感倾向
        mentioned = item.get("mentioned_relations", [])
        if isinstance(mentioned, list):
            for m in mentioned:
                if not isinstance(m, dict):
                    continue
                name = str(m.get("name", "")).strip()
                try:
                    sentiment = float(m.get("sentiment", 0))
                except (TypeError, ValueError):
                    continue
                if not name or abs(sentiment) < 0.2:
                    continue
                trow = conn.execute(
                    "SELECT user_id FROM users WHERE name = ?", (name,)
                ).fetchone()
                if not trow:
                    continue
                target_uid = trow["user_id"]
                if target_uid == user_id:
                    continue
                try:
                    database.update_observed_sentiment(user_id, target_uid, sentiment)
                    print(
                        f"[Relation] 👀 观察: {user_id[:8]} 对 {name} "
                        f"sentiment={sentiment:+.2f}",
                        flush=True,
                    )
                except Exception as e:
                    print(f"[Memory] ⚠️ 观察记录失败: {e}", flush=True)
        # to_user 的对话信号：说话人对目标用户的 observed_sentiment
        if addressed_to == "to_user" and target_user_id and target_user_id != speaker_id:
            try:
                sentiment = 0.2
                if any(w in user_message for w in _NEGATIVE_WORDS):
                    sentiment = -0.5
                database.update_observed_sentiment(speaker_id, target_user_id, sentiment)
                print(
                    f"[Relation] 👀 对话信号: {speaker_id[:8]} 对 {target_user_id[:8]} "
                    f"sentiment={sentiment:+.2f}",
                    flush=True,
                )
            except Exception as e:
                print(f"[Memory] ⚠️ to_user 观察失败: {e}", flush=True)

        if mem_type not in ("fact", "event", "emotion"):
            mem_type = "fact"

        if subject_name == "self":
            subject_name = current_user_name
            print(f"[Memory] ⏭️ 跳过: self 观察不走事实提取，走反思", flush=True)
            continue

        if subject_name in name_to_id:
            subject_id = name_to_id[subject_name]
            source_id = user_id
        else:
            print(f"[Memory] ⏭️ 跳过: 未知人名 {subject_name!r}", flush=True)
            continue

        if scope not in ("private", "shared"):
            scope = "private"

        # to_user 场景：关于目标用户的信息一律 shared（公开对话里说的）
        if addressed_to == "to_user" and target_user_id and subject_id == target_user_id:
            scope = "shared"

        if scope == "private" and subject_id != user_id:
            print(f"[Memory] ⏭️ 跳过: 不能把别人的私密记忆存在自己名下", flush=True)
            continue

        importance = _adjust_importance(mem_type, llm_imp, strong)
        # 解析过期时间
        

        expires_at = None
        if mem_type == "event":
            hint = item.get("expires_at_hint")
            if hint and isinstance(hint, str):
                expires_at = parse_time_hint(hint)
                if expires_at:
                    print(f"[Memory] 🕐 时间解析: {hint!r} → {expires_at[:10]}", flush=True)
                else:
                    print(f"[Memory] ⚠️ 时间表达解析失败: {hint!r}", flush=True)

        advance_minutes = 0
        if mem_type == "event":
            adv_hint = item.get("advance_hint")
            if adv_hint and isinstance(adv_hint, str):
                parsed = parse_advance_hint(adv_hint)
                if parsed:
                    advance_minutes = parsed
                    print(f"[Memory] 🕐 提前量解析: {adv_hint!r} → {advance_minutes} 分钟", flush=True)


        # invalidate/update：LLM 明确要取代旧记忆，跳过融合直接 insert + 标记
        if action in ("invalidate", "update") and target_id:
            row = conn.execute(
                "SELECT memory_id, content FROM user_memories WHERE memory_id LIKE ?",
                (f"{target_id}%",),
            ).fetchone()
            if row:
                old_id = row["memory_id"]
                new_id = database.insert_user_memory(
                    user_id=user_id,
                    mem_type=mem_type,
                    content=content,
                    importance=importance,
                    subject_id=subject_id,
                    scope=scope,
                    source_id=source_id,
                    expires_at=expires_at,
                    advance_minutes=advance_minutes,
                    is_reminder=is_reminder,
                )
                database.mark_superseded(
                    old_id, new_id=new_id,
                    reason="contradict" if action == "invalidate" else "update",
                )
                vector_store.update_user_memory_metadata(old_id, {"superseded_by": new_id})
                vector_store.add_user_memory(
                    new_id, content, user_id,
                    metadata={"subject_id": subject_id, "scope": scope,
                              "source_id": source_id, "type": mem_type},
                )
                saved += 1
                print(f"[Memory] 🔖 取代旧记忆: {row['content'][:30]} → {content[:50]}", flush=True)
                continue
            else:
                print(f"[Memory] ⚠️ 找不到目标记忆: {target_id}，按 add 处理", flush=True)

        # ===== 检索候选：只标 pending，不调 LLM（融合交后台） =====
        similar = vector_store.query_user_memories(
            content,
            where={"$and": [{"subject_id": subject_id}, {"scope": scope}]},
            top_k=5,
        )
        candidates = [
            c for c in similar
            if c["metadata"].get("type") == mem_type
            and c["distance"] < 0.15
            and c["metadata"].get("status", "consolidated") == "consolidated"
        ]
        candidates.sort(key=lambda c: c["distance"])

        # 完全相同：只 touch
        if candidates and candidates[0]["distance"] < 0.08:
            database.touch_user_memory(candidates[0]["memory_id"])
            print(
                f"[Memory] ⏭️ 跳过: 完全相同 (dist={candidates[0]['distance']:.3f})",
                flush=True,
            )
            continue

        # 写新记忆（consolidated，立即可用）
        memory_id = database.insert_user_memory(
            user_id=user_id,
            mem_type=mem_type,
            content=content,
            importance=importance,
            subject_id=subject_id,
            scope=scope,
            source_id=source_id,
            expires_at=expires_at,
            status="consolidated",
            advance_minutes=advance_minutes,
            is_reminder=is_reminder,
        )
        vector_store.add_user_memory(
            memory_id, content, user_id,
            metadata={
                "subject_id": subject_id, "scope": scope,
                "source_id": source_id, "type": mem_type,
                "status": "consolidated",
            },
        )

        # 相近旧记忆标 pending，等后台融合
        if candidates:
            for c in candidates:
                database.mark_pending_consolidate(c["memory_id"], new_id=memory_id)
                vector_store.update_user_memory_metadata(
                    c["memory_id"],
                    {"status": "pending_consolidate", "pending_new_id": memory_id},
                )
            print(
                f"[Memory] ⏳ 标 pending: {len(candidates)} 条旧记忆等后台融合",
                flush=True,
            )

        if mem_type == "fact" and subject_id == user_id and scope == "private":
            _maybe_update_user_name(user_id, content)

        if scope == "private" and subject_id == user_id:
            try:
                relationship.bump_private_intimacy(user_id)
            except Exception as e:
                print(f"[Memory] ⚠️ intimacy 更新失败: {e}", flush=True)

        saved += 1
        print(
            f"[Memory] 💾 记住: [{mem_type}] subject={subject_id[:8]} "
            f"scope={scope} imp={importance:.2f} | {content}",
            flush=True,
        )

    print(
        f"[Memory] ✅ 本轮新增: user_memories {saved} 条 / workspace {saved_ws} 条",
        flush=True,
    )
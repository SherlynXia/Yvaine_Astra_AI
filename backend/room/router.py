# backend/room/router.py
"""消息路由：实体靠关键词，意图靠 utterance_type 五类概率"""

import re

_AI_NAMES = {"渊鸢", "Yvaine", "yvaine", "YvaineAstra", "yvaineastra"}
_NEGATIVE_WORDS = ("烦", "讨厌", "别", "不想", "滚", "闭嘴")
_REPLY_PREFIXES = ("没", "是", "对", "嗯", "好", "不", "有", "在", "行", "可以")
_IMPERATIVE_WORDS = [
    "和她说", "和他说", "转告", "告诉她", "告诉他", "跟她说", "跟他说",
    "记得", "别忘了", "提醒我", "告诉我", "帮我", "回我",
]

# 指代词：utterance_type 的"指代旧话题"识别不准，用正则兜底
_REFERENCE_WORDS = ("那个", "那件", "上次", "之前", "刚才说", "刚才那个", "那事")


def _ut_probs(ut: dict) -> dict:
    return {
        "stmt": float(ut.get("陈述事实", 0.0)),
        "pref": float(ut.get("表达偏好", 0.0)),
        "cmd": float(ut.get("发起指令", 0.0)),
        "ref": float(ut.get("指代旧话题", 0.0)),
        "chat": float(ut.get("闲聊或提问", 0.0)),
    }


def classify_message(
    text: str,
    speaker_id: str,
    known_users: list[dict],
    utterance_type: dict | None = None,
    last_message: dict | None = None,
    other_active_count: int = 1,   # 房间里除当前说话人和 AI 外的活跃用户数；0 = 只有说话人和 AI
) -> dict:
    t = (text or "").strip()

    # ---- 0. 回答继承 ----
    if last_message and t:
        if (last_message.get("addressed_to") == "to_user"
                and last_message.get("target_user_id") == speaker_id
                and last_message.get("speaker_id")):
            if any(t[:2].startswith(p) for p in _REPLY_PREFIXES):
                last_speaker = last_message["speaker_id"]
                target_name = ""
                for u in known_users:
                    if u.get("user_id") == last_speaker:
                        target_name = u.get("name", "")
                        break
                return {
                    "addressed_to": "to_user",
                    "target_user_id": last_speaker,
                    "target_name": target_name,
                    "confidence": 0.75,
                }

    # 追问 AI：上一句是 AI 说的，这句是问句/接话 → to_ai
    if last_message and last_message.get("speaker_id") == "ai_self" and t:
        if "？" in t or "?" in t or any(w in t for w in ("怎么", "什么", "为什么", "如何", "吗")):
            return {"addressed_to": "to_ai", "target_user_id": "",
                    "target_name": "", "confidence": 0.8}

    if not t:
        return {"addressed_to": "unknown", "target_user_id": "", "target_name": "", "confidence": 0.0}

    p = _ut_probs(utterance_type or {})

    # ---- 1. 实体信号 ----
    mentioned = [
        (u["name"], u["user_id"])
        for u in known_users
        if u.get("name") and u["user_id"] != speaker_id
        and u["user_id"] != "ai_self" and u["name"] in t
    ]
    has_ai_name = any(name in t for name in _AI_NAMES)
    has_you_single = bool(re.search(r"你(?!们)", t))
    has_you_all = "你们" in t or "大家" in t or "各位" in t
    has_ref_word = any(w in t for w in _REFERENCE_WORDS)

    # "帮渊鸢/为渊鸢/给渊鸢" 是第三人称讨论 AI，不是对 AI 说
    ai_third_person = any(
        f"帮{n}" in t or f"为{n}" in t or f"给{n}" in t
        for n in _AI_NAMES
    )

    # "你向X/你给X/你跟X"：X 是第三方，"你"是 AI，判 to_ai
    names_pattern = "|".join(re.escape(u["name"]) for u in known_users if u.get("name"))
    if mentioned and re.search(rf"你(向|对|跟|给)['\"]?(她|他|它|{names_pattern})", t):
        return {"addressed_to": "to_ai", "target_user_id": "",
                "target_name": "", "confidence": 0.75}

    if has_ai_name and ai_third_person and not re.search(r"(帮我|你帮我|请帮)", t):
        if mentioned:
            name, uid = mentioned[0]
            return {"addressed_to": "to_user", "target_user_id": uid,
                    "target_name": name, "confidence": 0.75}
        return {"addressed_to": "to_all", "target_user_id": "",
                "target_name": "", "confidence": 0.6}

    # ---- 2. 提 AI 名字 ----
    if has_ai_name:
        if p["cmd"] >= 0.35 or p["chat"] >= 0.35:
            return {"addressed_to": "to_ai", "target_user_id": "", "target_name": "", "confidence": 0.9}
        if not mentioned:
            return {"addressed_to": "to_ai", "target_user_id": "", "target_name": "", "confidence": 0.85}
        if p["cmd"] >= 0.3 or p["pref"] >= 0.3:
            return {"addressed_to": "to_ai", "target_user_id": "", "target_name": "", "confidence": 0.8}
        return {"addressed_to": "to_ai", "target_user_id": "", "target_name": "", "confidence": 0.7}

    # ---- 3. 提其他用户（没提 AI）----
    if mentioned:
        name, uid = mentioned[0]
        if has_you_single:
            return {"addressed_to": "to_user", "target_user_id": uid, "target_name": name, "confidence": 0.85}
        for n, u in mentioned:
            if t.startswith(n):
                return {"addressed_to": "to_user", "target_user_id": u, "target_name": n, "confidence": 0.8}
        if p["cmd"] >= 0.35 or p["chat"] >= 0.35:
            return {"addressed_to": "to_user", "target_user_id": uid, "target_name": name, "confidence": 0.75}
        if p["pref"] >= 0.35:
            return {"addressed_to": "to_user", "target_user_id": uid, "target_name": name, "confidence": 0.7}
        return {"addressed_to": "to_user", "target_user_id": uid, "target_name": name, "confidence": 0.6}

    # ---- 4. 没提具体人 ----
    if has_you_all:
        if other_active_count == 0:
            # 房间里只有说话人 + AI，"你们"指 AI
            return {"addressed_to": "to_ai", "target_user_id": "",
                    "target_name": "", "confidence": 0.7}
        return {"addressed_to": "to_all", "target_user_id": "",
                "target_name": "", "confidence": 0.7}

    # 祈使/任务词：有上下文时继承上一句的对象，无上下文默认 to_ai
    if any(w in t for w in _IMPERATIVE_WORDS):
        if (last_message
                and last_message.get("addressed_to") == "to_user"
                and last_message.get("target_user_id") == speaker_id
                and last_message.get("speaker_id")):
            last_speaker = last_message["speaker_id"]
            target_name = ""
            for u in known_users:
                if u.get("user_id") == last_speaker:
                    target_name = u.get("name", "")
                    break
            return {"addressed_to": "to_user", "target_user_id": last_speaker,
                    "target_name": target_name, "confidence": 0.7}
        return {"addressed_to": "to_ai", "target_user_id": "",
                "target_name": "", "confidence": 0.65}

    if p["ref"] >= 0.3 or has_ref_word:
        return {"addressed_to": "to_ai", "target_user_id": "",
                "target_name": "", "confidence": 0.6}

    if p["cmd"] >= 0.4:
        return {"addressed_to": "to_ai", "target_user_id": "",
                "target_name": "", "confidence": 0.6}

    if p["pref"] >= 0.4:
        if other_active_count == 0:
            return {"addressed_to": "to_ai", "target_user_id": "",
                    "target_name": "", "confidence": 0.55}
        return {"addressed_to": "to_all", "target_user_id": "",
                "target_name": "", "confidence": 0.55}

    # 兜底：只有说话人 + AI 时，默认是对 AI 说的
    if other_active_count == 0:
        return {"addressed_to": "to_ai", "target_user_id": "",
                "target_name": "", "confidence": 0.45}
    return {"addressed_to": "unknown", "target_user_id": "",
            "target_name": "", "confidence": 0.3}
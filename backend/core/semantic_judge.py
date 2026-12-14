# backend/core/semantic_judge.py
"""Ruhui 语义判断：给 retriever 提供意图概率信号"""

import os
import time
from pathlib import Path

_MODEL_PATH = Path(__file__).parent.parent / "models" / "ruhui"

_agent = None


def _get_agent():
    global _agent
    if _agent is None:
        import os
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        
        # 0.8B 模型的本地路径（下载的目录）
        llm_path = _MODEL_PATH / "0.8B"
        
        if llm_path.exists():
            from ruhui.llm import LLMAgent
            _agent = LLMAgent(checkpoint_dir=str(llm_path))
            print(f"[Semantic] ✅ Ruhui LLM(0.8B) 已加载: {llm_path}", flush=True)
        else:
            # 回退到 bert 后端（如果 0.8B 目录不存在）
            import ruhui
            _agent = ruhui.load(str(_MODEL_PATH))
            print(f"[Semantic] ✅ Ruhui BERT(322M) 已加载: {_MODEL_PATH}", flush=True)
    return _agent


def _extract_prob(value) -> float:
    """从 Ruhui 返回的 dict 里取概率。实际结构：answers.<name>.noul"""
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, dict):
        for key in ("noul", "prob", "probability", "positive_prob", "score", "confidence"):
            if key in value and isinstance(value[key], (int, float)):
                return float(value[key])
    return 0.0

def _extract_choice(value) -> dict:
    """从 Ruhui choice 返回里取概率分布。实际结构：{type, choice, confidence, probabilities}"""
    if not isinstance(value, dict):
        return {}
    probs = value.get("probabilities")
    if isinstance(probs, dict):
        return {k: float(v) for k, v in probs.items() if isinstance(v, (int, float))}
    # 容错：只有 choice 没有分布
    choice = value.get("choice")
    if choice:
        return {choice: 1.0}
    return {}

def judge_injection(query: str) -> dict:
    """判断当前 query 是否涉及工作/关系/指令，返回概率 0-1。失败返回全 0。"""
    empty = {"work_prob": 0.0, "relation_prob": 0.0, "command_prob": 0.0, "utterance_type": {},}
    if not query or not query.strip():
        return empty
    try:
        agent = _get_agent()
        t0 = time.time()
        result = agent.predict(
            {"message": query.strip()},
            {
                "is_work_topic": {
                    "type": "noul",
                    "instructions": "这句话是在谈论工作、项目、创作或技术吗？",
                },
                "is_relation_topic": {
                    "type": "noul",
                    "instructions": "这句话是在谈论人际关系、情感或社交吗？",
                },
                "is_command": {
                    "type": "noul",
                    "instructions": "这句话是在发起指令或请求（如'帮我做X'），而不是陈述或闲聊吗？",
                },
                "utterance_type": {
                    "type": "choice",
                    "instructions": "这句话属于哪一类？",
                    "criteria": {
                        "陈述事实": "陈述一个事实或状态",
                        "表达偏好": "表达喜好、厌恶或意愿",
                        "发起指令": "请求或命令 AI 做某事",
                        "指代旧话题": "指代之前聊过的话题或事件",
                        "闲聊或提问": "日常寒暄、闲聊或提问",
                    },
                },
            },
        )
        elapsed_ms = (time.time() - t0) * 1000
        if elapsed_ms > 200:
            print(f"[Semantic] ⏱️ 慢查询 {elapsed_ms:.0f}ms | {query[:30]!r}", flush=True)

        answers = result.get("answers", {})
        return {
            "work_prob": _extract_prob(answers.get("is_work_topic")),
            "relation_prob": _extract_prob(answers.get("is_relation_topic")),
            "command_prob": _extract_prob(answers.get("is_command")),
            "utterance_type": _extract_choice(answers.get("utterance_type")),
        }
    except Exception as e:
        print(f"[Semantic] ⚠️ 判断失败，返回 0: {e}", flush=True)
        return empty
# backend/memory/injection_controller.py
"""注入控制器：纯规则，消费语义信号 + 外部状态，决定注入哪些段。不碰检索、不碰组装。"""


def select_injection(
    sem: dict,
    has_known_name: bool,
    external_state: dict | None = None,
) -> dict:
    """
    输入：
      sem: {work_prob, relation_prob, command_prob}（0.8B 后端的输出，0–1）
      has_known_name: 当前 query 是否命中已知人名
      external_state: {is_proactive, turn_count}，暂时可选
    输出：
      {inject_workspace, inject_relation, work_score, relation_score}
    """
    ext = external_state or {}
    # 指令概率取两个信号的最大值：noul 二分类 + utterance_type 五分类的"发起指令"
    ut = sem.get("utterance_type") or {}
    command_prob = max(
        float(sem.get("command_prob", 0.0)),
        float(ut.get("发起指令", 0.0)),
    )
    command_penalty = command_prob * 0.3

    work_score = float(sem.get("work_prob", 0.0)) - command_penalty
    relation_score = (
        (0.3 if has_known_name else 0.0)
        + float(sem.get("relation_prob", 0.0))
        - command_penalty
    )

    # 主动对话场景：关系段优先，工作段降权
    if ext.get("is_proactive"):
        relation_score += 0.1
        work_score -= 0.1

    return {
        "inject_workspace": work_score >= 0.4,
        "inject_relation": relation_score >= 0.4,
        "work_score": round(work_score, 3),
        "relation_score": round(relation_score, 3),
    }
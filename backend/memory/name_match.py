# backend/memory/name_match.py
"""名字匹配：长名字优先占位，短名字跳过被长名字占用的区间。"""


def match_names_in_text(text: str, names: list[str]) -> list[str]:
    """
    返回 text 中命中的名字列表。长名字先匹配并占用区间，短名字跳过被占用的区间。
    """
    if not text or not names:
        return []

    sorted_names = sorted([n for n in names if n], key=len, reverse=True)
    occupied = [False] * len(text)
    matched = []

    for name in sorted_names:
        start = 0
        while True:
            idx = text.find(name, start)
            if idx < 0:
                break
            end = idx + len(name)
            if not any(occupied[idx:end]):
                matched.append(name)
                for i in range(idx, end):
                    occupied[i] = True
            start = idx + 1

    return matched


def has_any_name(text: str, names: list[str]) -> bool:
    return bool(match_names_in_text(text, names))
# backend/knowledge/collect.py
"""知识数据采集：bare profile，不带人格，不走记忆"""

import asyncio
import json
import os
from pathlib import Path

from dotenv import load_dotenv
load_dotenv(Path(__file__).parent.parent / ".env")

from llm import DeepSeekProvider
from memory import database

BARE_PROMPT = "你是一个知识助手，用中文准确、有条理地回答。不要添加语气词或角色扮演。"
CONCURRENCY = 3


async def collect_one(provider, domain: str, question: str, sem: asyncio.Semaphore):
    async with sem:
        try:
            raw = await provider.chat(
                [
                    {"role": "system", "content": BARE_PROMPT},
                    {"role": "user", "content": question},
                ],
                temperature=0.3,
                max_tokens=800,
            )
        except Exception as e:
            print(f"❌ [{domain}] {question[:20]}: {e}")
            return

        if not raw or not raw.strip():
            print(f"⚠️ [{domain}] {question[:20]}: 空返回")
            return

        message_id = f"kb_{domain}_{abs(hash(question))}"
        database.insert_feedback(
            message_id=message_id,
            session_id="knowledge_collect",
            user_id="ai_self",
            user_message=question,
            ai_reply=raw.strip(),
            emotion="",
            tts_emotion="",
            entropy_score=None,
            value_tier="manual",
            manual_rating=None,
            prompt_profile="bare",
        )
        print(f"✅ [{domain}] {question[:30]}")


async def main():
    questions_path = Path(__file__).parent / "questions.json"
    if not questions_path.exists():
        print(f"❌ 找不到 {questions_path}")
        return

    questions = json.loads(questions_path.read_text(encoding="utf-8"))
    total = sum(len(qs) for qs in questions.values())
    print(f"📋 共 {total} 个问题，{len(questions)} 个领域")

    api_key = os.getenv("DEEPSEEK_API_KEY", "")
    if not api_key:
        print("❌ DEEPSEEK_API_KEY 未配置")
        return

    provider = DeepSeekProvider(api_key=api_key)
    sem = asyncio.Semaphore(CONCURRENCY)

    tasks = []
    for domain, qs in questions.items():
        for q in qs:
            tasks.append(collect_one(provider, domain, q, sem))

    await asyncio.gather(*tasks)
    print(f"\n✅ 采集完成，共 {total} 条，写入 feedback (prompt_profile='bare')")


if __name__ == "__main__":
    asyncio.run(main())
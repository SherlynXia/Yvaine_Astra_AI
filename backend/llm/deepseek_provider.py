import json
import httpx
from typing import AsyncIterator
from .base import LLMProvider


class DeepSeekProvider(LLMProvider):
    def __init__(self, api_key: str, model: str = "deepseek-flash",
                 temperature: float = 0.8):
        self.api_key = api_key
        self.model = model
        self.temperature = temperature
        print(f"[LLM] 🐋 DeepSeekProvider: model={model}", flush=True)

    async def chat(self, messages: list[dict], temperature: float | None = None, max_tokens: int | None = None) -> str:
        result = ""
        async for chunk in self.chat_stream(messages, temperature=temperature, max_tokens=max_tokens):
            result += chunk
        return result

    async def chat_stream(self, messages: list[dict], temperature: float | None = None, max_tokens: int | None = None) -> AsyncIterator[str]:
        temp = temperature if temperature is not None else self.temperature
        timeout = httpx.Timeout(60.0, read=None)
        async with httpx.AsyncClient(timeout=timeout) as client:
            async with client.stream(
                "POST",
                "https://api.deepseek.com/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self.model,
                    "messages": messages,
                    "temperature": temp,
                    "max_tokens": max_tokens if max_tokens is not None else 1500,
                    "stream": True,
                },
            ) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        return
                    try:
                        data = json.loads(payload)
                    except json.JSONDecodeError:
                        continue

                    # 检测错误响应（DeepSeek 出错时返回 {"error": {...}}，之前被静默忽略）
                    if data.get("error"):
                        err = data["error"]
                        print(
                            f"[LLM] ❌ DeepSeek API 错误: "
                            f"{json.dumps(err, ensure_ascii=False)[:300]}",
                            flush=True,
                        )
                        return

                    choices = data.get("choices") or []
                    if not choices:
                        # 非预期结构（无 choices 也无 error），打印一次看看
                        print(
                            f"[LLM] ⚠️ DeepSeek 返回无 choices: "
                            f"{json.dumps(data, ensure_ascii=False)[:300]}",
                            flush=True,
                        )
                        continue

                    delta = choices[0].get("delta", {}) or {}
                    content = delta.get("content", "")
                    if content:
                        yield content
                    else:
                        fr = choices[0].get("finish_reason")
                        if fr:
                            # 诊断：打印 delta 全部字段（看有没有 reasoning_content）
                            print(
                                f"[LLM] ⚠️ 空 content, finish_reason={fr!r} | "
                                f"delta_keys={list(delta.keys())} | "
                                f"reasoning_len={len(delta.get('reasoning_content') or '')} | "
                                f"delta_preview={json.dumps(delta, ensure_ascii=False)[:300]}",
                                flush=True,
                            )
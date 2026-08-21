"""OpenAI 兼容 LLM 客户端。

接入任意 chat/completions 实现：OpenAI / DeepSeek / 通义千问 / 智谱 /
本地 vLLM / Ollama（需 OpenAI 兼容端点）。统一 JSON 输出解析；
调用失败抛 LLMError，由上层降级到规则基线（策略：宁可保守不可误判）。
"""

from __future__ import annotations

import json

import httpx


class LLMError(Exception):
    pass


class LLMClient:
    def __init__(self, base_url: str, api_key: str, model: str, timeout: float = 20.0):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    @property
    def provider(self) -> str:
        """从 base_url 猜测服务商（仅展示用）。"""
        host = self.base_url.split("//")[-1].split("/")[0]
        for known in ("api.deepseek.com", "dashscope", "open.bigmodel.cn",
                      "api.openai.com", "localhost", "127.0.0.1"):
            if known in host:
                return {"api.deepseek.com": "DeepSeek",
                        "dashscope": "通义千问(阿里云)",
                        "open.bigmodel.cn": "智谱GLM",
                        "api.openai.com": "OpenAI",
                        "localhost": "本地服务(vLLM/Ollama等)",
                        "127.0.0.1": "本地服务(vLLM/Ollama等)"}[known]
        return host

    def chat(self, system: str, user: str) -> str:
        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
        }
        try:
            resp = httpx.post(url, headers=headers, json=body, timeout=self.timeout)
            resp.raise_for_status()
            data = resp.json()
            return data["choices"][0]["message"]["content"]
        except Exception as e:  # 网络/超时/HTTP/解析失败统一降级
            raise LLMError(f"LLM call failed: {e}") from e

    def chat_json(self, system: str, user: str) -> dict:
        text = self.chat(system, user)
        try:
            obj = json.loads(text)
        except json.JSONDecodeError as e:
            start, end = text.find("{"), text.rfind("}")
            if start >= 0 and end > start:
                obj = json.loads(text[start:end + 1])  # 容忍 markdown 代码块包裹
            else:
                raise LLMError(f"LLM returned non-JSON: {text[:200]}") from e
        if not isinstance(obj, dict):
            raise LLMError("LLM JSON is not an object")
        return obj

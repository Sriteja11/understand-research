import os
import json
import asyncio
from typing import AsyncIterator
import httpx
from backend.app.llm.base import LLMProvider
from backend.app.config import settings, is_placeholder_secret

# Fallback sequence of robust free models on OpenRouter
DEFAULT_FREE_MODELS = [
    "openrouter/free",
    "qwen/qwen3-coder:free",
    "meta-llama/llama-3.3-70b-instruct:free",
    "google/gemma-4-31b-it:free"
]

class OpenRouterProvider(LLMProvider):
    """OpenRouter LLM provider with multi-model fallback and streaming support."""

    def __init__(self, api_key: str = None, model: str = None, base_url: str = None):
        self.api_key = api_key or settings.openrouter_api_key or os.environ.get("OPENROUTER_API_KEY", "")
        if is_placeholder_secret(self.api_key):
            raise ValueError(
                "OPENROUTER_API_KEY is not set. Set OPENROUTER_API_KEY in .env or switch LLM_PROVIDER."
            )
        self.primary_model = model or settings.openrouter_model
        self.base_url = (base_url or settings.openrouter_base_url).rstrip("/")
        
        # Build fallback model list ensuring primary is first
        self.candidate_models = [self.primary_model]
        for m in DEFAULT_FREE_MODELS:
            if m not in self.candidate_models:
                self.candidate_models.append(m)

    def _get_headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "HTTP-Referer": "https://github.com/understand-research",
            "X-Title": "Evidence Grounded AI Research Assistant",
            "Content-Type": "application/json"
        }

    @staticmethod
    def _build_messages(prompt: str, system_prompt: str = "") -> list[dict[str, str]]:
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        return messages

    async def generate(self, prompt: str, system_prompt: str = "") -> str:
        messages = self._build_messages(prompt, system_prompt)
        last_error: Exception | None = None
        timeout = httpx.Timeout(connect=10.0, read=25.0, write=10.0, pool=10.0)

        async with httpx.AsyncClient(timeout=timeout) as client:
            for model in self.candidate_models:
                try:
                    payload = {
                        "model": model,
                        "messages": messages,
                        "temperature": 0.1,
                        "top_p": 0.9,
                        "stream": False
                    }
                    resp = await client.post(
                        f"{self.base_url}/chat/completions",
                        headers=self._get_headers(),
                        json=payload
                    )
                    if resp.status_code in (401, 403):
                        raise PermissionError(
                            f"OpenRouter authentication failed (HTTP {resp.status_code}). Check OPENROUTER_API_KEY."
                        )
                    if resp.status_code == 429:
                        last_error = RuntimeError(f"Rate limited (429) on model {model}")
                        await asyncio.sleep(0.25)
                        continue
                    resp.raise_for_status()
                    data = resp.json()
                    if isinstance(data, dict) and data.get("error"):
                        raise RuntimeError(f"OpenRouter API error ({model}): {data['error']}")
                    choices = data.get("choices") or []
                    content = choices[0].get("message", {}).get("content", "") if choices else ""
                    if content and content.strip():
                        return content.strip()
                    last_error = RuntimeError(f"Empty response returned by model {model}")
                except PermissionError:
                    raise
                except Exception as e:
                    last_error = e
                    continue

        raise RuntimeError(f"OpenRouter generation failed across all models: {last_error}")

    async def stream(self, prompt: str, system_prompt: str = "") -> AsyncIterator[str]:
        messages = self._build_messages(prompt, system_prompt)
        last_error: Exception | None = None
        timeout = httpx.Timeout(connect=10.0, read=25.0, write=10.0, pool=10.0)

        async with httpx.AsyncClient(timeout=timeout) as client:
            for model in self.candidate_models:
                yielded_any = False
                try:
                    payload = {
                        "model": model,
                        "messages": messages,
                        "temperature": 0.1,
                        "top_p": 0.9,
                        "stream": True
                    }
                    async with client.stream(
                        "POST",
                        f"{self.base_url}/chat/completions",
                        headers=self._get_headers(),
                        json=payload
                    ) as response:
                        if response.status_code in (401, 403):
                            raise PermissionError(
                                f"OpenRouter authentication failed (HTTP {response.status_code}). Check OPENROUTER_API_KEY."
                            )
                        if response.status_code == 429:
                            last_error = RuntimeError(f"Rate limited (429) on model {model}")
                            await asyncio.sleep(0.25)
                            continue
                        response.raise_for_status()

                        async for line in response.aiter_lines():
                            if not line:
                                continue
                            if line.startswith("data:"):
                                data_str = line[5:].strip()
                                if data_str == "[DONE]":
                                    break
                                try:
                                    parsed = json.loads(data_str)
                                except json.JSONDecodeError:
                                    continue
                                if isinstance(parsed, dict) and parsed.get("error"):
                                    raise RuntimeError(f"OpenRouter stream error ({model}): {parsed['error']}")
                                choices = parsed.get("choices") or []
                                if not choices:
                                    continue
                                delta = choices[0].get("delta") or {}
                                token = delta.get("content") or ""
                                if token:
                                    yielded_any = True
                                    yield token
                        if yielded_any:
                            return
                        last_error = RuntimeError(f"Empty stream returned by model {model}")
                except PermissionError:
                    raise
                except Exception as e:
                    last_error = e
                    if yielded_any:
                        raise RuntimeError(f"OpenRouter stream interrupted ({model}): {e}") from e
                    continue

        raise RuntimeError(
            f"OpenRouter streaming failed across all candidate models: {last_error or 'no content returned'}"
        )


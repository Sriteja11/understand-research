import json
import pytest
import httpx
from backend.app.llm import get_llm_provider
from backend.app.llm.openrouter import OpenRouterProvider, DEFAULT_FREE_MODELS


def test_openrouter_provider_initialization():
    provider = OpenRouterProvider(
        api_key="sk-or-test-key",
        model="openrouter/free"
    )
    assert provider.primary_model == "openrouter/free"
    assert "openrouter/free" in provider.candidate_models
    assert len(provider.candidate_models) >= len(DEFAULT_FREE_MODELS)


def test_openrouter_factory():
    provider = get_llm_provider("openrouter")
    assert isinstance(provider, OpenRouterProvider)


def test_openrouter_rejects_placeholder_api_key():
    with pytest.raises(ValueError, match="OPENROUTER_API_KEY is not set"):
        OpenRouterProvider(api_key="your_openrouter_api_key_here", model="openrouter/free")


@pytest.mark.asyncio
async def test_openrouter_stream_429_all_models_raises(monkeypatch):
    import backend.app.llm.openrouter as or_mod

    called_models = []

    class FakeStreamResponse:
        def __init__(self, status_code: int, lines: list[str] | None = None):
            self.status_code = status_code
            self._lines = lines or []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def raise_for_status(self):
            if self.status_code >= 400:
                req = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
                resp = httpx.Response(self.status_code, request=req)
                raise httpx.HTTPStatusError(f"HTTP {self.status_code}", request=req, response=resp)

        async def aiter_lines(self):
            for ln in self._lines:
                yield ln

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method, url, headers=None, json=None):
            called_models.append(json["model"])
            return FakeStreamResponse(429)

    async def fast_sleep(_sec):
        return None

    monkeypatch.setattr(or_mod.httpx, "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(or_mod.asyncio, "sleep", fast_sleep)

    provider = OpenRouterProvider(api_key="sk-or-test-key", model="openrouter/free")
    with pytest.raises(RuntimeError, match="429"):
        async for _ in provider.stream("hello"):
            pass
    assert len(called_models) == len(provider.candidate_models)


@pytest.mark.asyncio
async def test_openrouter_stream_401_fails_fast_and_sse_error_falls_back(monkeypatch):
    import backend.app.llm.openrouter as or_mod

    called_models = []
    mode = {"type": "401"}

    class FakeStreamResponse:
        def __init__(self, status_code: int, lines: list[str] | None = None):
            self.status_code = status_code
            self._lines = lines or []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def raise_for_status(self):
            if self.status_code >= 400:
                req = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
                resp = httpx.Response(self.status_code, request=req)
                raise httpx.HTTPStatusError(f"HTTP {self.status_code}", request=req, response=resp)

        async def aiter_lines(self):
            for ln in self._lines:
                yield ln

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method, url, headers=None, json=None):
            called_models.append(json["model"])
            if mode["type"] == "401":
                return FakeStreamResponse(401)
            if len(called_models) == 1:
                return FakeStreamResponse(200, [f'data: {json_dumps_err()}'])
            return FakeStreamResponse(
                200,
                [
                    'data: {"choices":[{"delta":{"content":"Fallback "}}]}',
                    'data: {"choices":[{"delta":{"content":"works"}}]}',
                    "data: [DONE]",
                ],
            )

    def json_dumps_err():
        return json.dumps({"error": {"message": "provider overloaded"}})

    monkeypatch.setattr(or_mod.httpx, "AsyncClient", FakeAsyncClient)

    provider = OpenRouterProvider(api_key="sk-or-test-key", model="openrouter/free")
    with pytest.raises(PermissionError, match="401"):
        async for _ in provider.stream("hello"):
            pass
    assert len(called_models) == 1

    called_models.clear()
    mode["type"] = "fallback"
    tokens = []
    async for tok in provider.stream("hello"):
        tokens.append(tok)
    assert "".join(tokens) == "Fallback works"
    assert len(called_models) == 2


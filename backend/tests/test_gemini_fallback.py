"""
Tests for GeminiProvider (sole AI provider): ordered model fallback chain,
cooldown circuit-breaker, native JSON mode, systemInstruction forwarding,
thought-part filtering, and response cache.

Default chain:
  gemini-4-helium -> gemini-4-hydrogen -> gemini-3.5-flash-lite.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.integrations.ai.gemini import (
    GeminiProvider,
    LLMResponseCache,
    clear_model_cooldowns,
)


@pytest.fixture(autouse=True)
def reset_cooldowns():
    clear_model_cooldowns()
    yield
    clear_model_cooldowns()


def _mock_response(status_code: int, json_body: dict | None = None, text: str = ""):
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    resp.json.return_value = json_body or {}
    resp.raise_for_status.return_value = None
    if status_code >= 400:
        req = httpx.Request("POST", "https://generativelanguage.googleapis.com/test")
        http_resp = httpx.Response(status_code, request=req, text=text)
        resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            f"HTTP {status_code}", request=req, response=http_resp
        )
    return resp


def _gemini_ok(text: str, *, include_thought: bool = False):
    parts = []
    if include_thought:
        parts.append({"text": "internal reasoning", "thought": True})
    parts.append({"text": text})
    return _mock_response(
        200,
        {"candidates": [{"content": {"parts": parts}}]},
    )


@pytest.mark.asyncio
async def test_primary_helium_succeeds_without_fallback():
    """When gemini-4-helium succeeds, fallback models are not called."""
    provider = GeminiProvider(
        api_key="test-key",
        model="gemini-4-helium",
        fallback_models="gemini-4-hydrogen,gemini-3.5-flash-lite",
    )
    mock_client = MagicMock()
    mock_client.post = AsyncMock(return_value=_gemini_ok("OK"))

    with patch("app.integrations.ai.gemini.get_shared_client", return_value=mock_client):
        result = await provider.generate("Say OK", bypass_cache=True)

    assert result == "OK"
    assert provider.last_used_provider == "gemini"
    assert provider.last_used_model == "gemini-4-helium"
    assert mock_client.post.call_count == 1
    assert "gemini-4-helium:generateContent" in mock_client.post.call_args.args[0]


@pytest.mark.asyncio
async def test_system_prompt_and_json_mode_forwarded():
    """system_prompt maps to systemInstruction and format='json' enables responseMimeType."""
    provider = GeminiProvider(
        api_key="test-key",
        model="gemini-4-helium",
        fallback_models="gemini-4-hydrogen",
    )
    mock_client = MagicMock()
    mock_client.post = AsyncMock(return_value=_gemini_ok('{"ok":true}'))

    with patch("app.integrations.ai.gemini.get_shared_client", return_value=mock_client):
        result = await provider.generate(
            "Return JSON",
            system_prompt="You are a bar-raiser interviewer.",
            format="json",
            options={"temperature": 0.25, "num_predict": 1500},
            bypass_cache=True,
        )

    assert result == '{"ok":true}'
    sent_payload = mock_client.post.call_args.kwargs["json"]
    assert sent_payload["systemInstruction"]["parts"][0]["text"] == "You are a bar-raiser interviewer."
    assert sent_payload["generationConfig"]["responseMimeType"] == "application/json"
    assert sent_payload["generationConfig"]["temperature"] == 0.25
    assert sent_payload["generationConfig"]["maxOutputTokens"] == 1500


@pytest.mark.asyncio
async def test_thought_parts_are_excluded():
    """Internal Gemini thinking parts (thought=True) must not leak into output."""
    provider = GeminiProvider(
        api_key="test-key",
        model="gemini-4-helium",
        fallback_models="gemini-4-hydrogen",
    )
    mock_client = MagicMock()
    mock_client.post = AsyncMock(
        return_value=_gemini_ok('{"status":"ok"}', include_thought=True)
    )

    with patch("app.integrations.ai.gemini.get_shared_client", return_value=mock_client):
        result = await provider.generate("Return JSON", bypass_cache=True)

    assert result == '{"status":"ok"}'


@pytest.mark.asyncio
async def test_helium_unavailable_falls_back_to_hydrogen():
    """If gemini-4-helium returns 503, provider falls back to gemini-4-hydrogen."""
    provider = GeminiProvider(
        api_key="test-key",
        model="gemini-4-helium",
        fallback_models="gemini-4-hydrogen,gemini-3.5-flash-lite",
    )
    mock_client = MagicMock()
    mock_client.post = AsyncMock(
        side_effect=[
            _mock_response(503, text="high demand"),
            _gemini_ok("From hydrogen"),
        ]
    )

    with patch("app.integrations.ai.gemini.get_shared_client", return_value=mock_client):
        result = await provider.generate("Hello", bypass_cache=True)

    assert result == "From hydrogen"
    assert provider.last_used_provider == "gemini"
    assert provider.last_used_model == "gemini-4-hydrogen"
    assert mock_client.post.call_count == 2


@pytest.mark.asyncio
async def test_cooldown_skips_slow_primary_on_next_request():
    """After a model times out, subsequent requests skip it immediately during cooldown."""
    provider = GeminiProvider(
        api_key="test-key",
        model="gemini-4-helium",
        fallback_models="gemini-4-hydrogen,gemini-3.5-flash-lite",
        cooldown_seconds=120.0,
    )
    mock_client = MagicMock()
    mock_client.post = AsyncMock(
        side_effect=[
            httpx.ReadTimeout("helium slow"),
            httpx.ReadTimeout("hydrogen slow"),
            _gemini_ok("Fast 3.5"),
            _gemini_ok("Fast 3.5 second call"),
        ]
    )

    with patch("app.integrations.ai.gemini.get_shared_client", return_value=mock_client):
        r1 = await provider.generate("First", bypass_cache=True)
        r2 = await provider.generate("Second", bypass_cache=True)

    assert r1 == "Fast 3.5"
    assert r2 == "Fast 3.5 second call"
    assert mock_client.post.call_count == 4
    assert "gemini-3.5-flash-lite:generateContent" in mock_client.post.call_args_list[3].args[0]


@pytest.mark.asyncio
async def test_all_cooled_down_retries_transient_503_before_timed_out_models():
    """When all models are cooling down, transient 503 (30s) is retried before 180s timeouts."""
    provider = GeminiProvider(
        api_key="test-key",
        model="gemini-4-helium",
        fallback_models="gemini-4-hydrogen,gemini-3.5-flash-lite",
        cooldown_seconds=180.0,
    )
    mock_client = MagicMock()
    mock_client.post = AsyncMock(
        side_effect=[
            httpx.ReadTimeout("helium slow"),
            httpx.ReadTimeout("hydrogen slow"),
            _mock_response(503, text="flash-lite brief spike"),
            _gemini_ok("Fast 3.5 recovered"),
        ]
    )

    with patch("app.integrations.ai.gemini.get_shared_client", return_value=mock_client):
        with pytest.raises(ConnectionError, match="All Gemini models unavailable"):
            await provider.generate("First", bypass_cache=True)
        r2 = await provider.generate("Second", bypass_cache=True)

    assert r2 == "Fast 3.5 recovered"
    assert "gemini-3.5-flash-lite:generateContent" in mock_client.post.call_args_list[3].args[0]


@pytest.mark.asyncio
async def test_missing_api_key_raises_connection_error():
    """Missing GEMINI_API_KEY raises ConnectionError cleanly."""
    provider = GeminiProvider(api_key="")
    with pytest.raises(ConnectionError, match="GEMINI_API_KEY is not configured"):
        await provider.generate("Hello", bypass_cache=True)


@pytest.mark.asyncio
async def test_auth_error_raises_runtime_error_immediately():
    """HTTP 401/403 should stop immediately without retrying remaining models."""
    provider = GeminiProvider(
        api_key="bad-key",
        model="gemini-4-helium",
        fallback_models="gemini-4-hydrogen,gemini-3.5-flash-lite",
    )
    mock_client = MagicMock()
    mock_client.post = AsyncMock(return_value=_mock_response(403, text="invalid key"))

    with patch("app.integrations.ai.gemini.get_shared_client", return_value=mock_client):
        with pytest.raises(RuntimeError, match="invalid or lacks permission"):
            await provider.generate("Hello", bypass_cache=True)

    assert mock_client.post.call_count == 1


@pytest.mark.asyncio
async def test_health_check_returns_false_when_unreachable():
    """health_check() returns False when Gemini API is unreachable."""
    provider = GeminiProvider(
        api_key="test-key",
        model="gemini-4-helium",
        fallback_models="gemini-4-hydrogen",
    )
    mock_client = MagicMock()
    mock_client.get = AsyncMock(side_effect=httpx.ConnectError("down"))

    with patch("app.integrations.ai.gemini.get_shared_client", return_value=mock_client):
        healthy = await provider.health_check()

    assert healthy is False


def test_default_model_chain_config():
    """Default Settings should configure helium -> hydrogen -> 3.5-flash-lite chain."""
    from app.core.config import Settings

    s = Settings(
        _env_file=None,
        DATABASE_URL="postgresql+asyncpg://test:test@localhost:5432/test",
        DATABASE_URL_SYNC="postgresql://test:test@localhost:5432/test",
    )
    assert s.GEMINI_MODEL == "gemini-4-helium"
    assert s.GEMINI_FALLBACK_MODELS == "gemini-4-hydrogen,gemini-3.5-flash-lite"


def test_llm_response_cache():
    """LLMResponseCache should cache entries, expire by TTL, and evict LRU items."""
    cache = LLMResponseCache(maxsize=3, default_ttl=60.0)
    k1 = cache.make_key("gemini-4-helium", "hello", {})
    k2 = cache.make_key("gemini-4-helium", "world", {})

    cache.set(k1, "response 1")
    assert cache.get(k1) == "response 1"
    assert cache.get(k2) is None

    cache.set(k2, "expired", ttl=-1.0)
    assert cache.get(k2) is None

    cache.set("a", "1")
    cache.set("b", "2")
    cache.set("c", "3")
    cache.set("d", "4")
    assert cache.get("a") is None
    assert cache.get("d") == "4"

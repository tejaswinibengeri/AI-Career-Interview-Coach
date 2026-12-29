"""
Google Gemini AI provider implementation (sole AI backend).

Connects to the Gemini API (generativelanguage.googleapis.com) with:
  • Ordered model fallback chain (default: gemini-4-helium -> gemini-4-hydrogen -> gemini-3.5-flash-lite)
  • Per-model cooldown circuit breaker so slow/down models don't stall every request
  • Native JSON mode (responseMimeType="application/json") when format="json" is requested
  • Per-task system prompts via ``system_prompt`` kwarg (mapped to ``systemInstruction``)
  • Thought-part filtering for Gemini thinking models
  • Persistent httpx connection pool & in-memory LRU/TTL response cache
"""

import base64
import hashlib
import logging
import time
from collections import OrderedDict
from typing import Any

import httpx

from app.core.config import settings
from app.integrations.ai.base import AIProvider
from app.integrations.ai.prompts import DEFAULT_SYSTEM_PROMPT

logger = logging.getLogger(__name__)

# Gemini REST endpoints (v1beta supports Gemini 2.x / 3.x / 4.x models)
_GEMINI_GENERATE_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
)
_GEMINI_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"


class LLMResponseCache:
    """High-speed in-memory LRU cache with TTL expiration for LLM responses."""

    def __init__(self, maxsize: int = 500, default_ttl: float = 1800.0):
        self.maxsize = maxsize
        self.default_ttl = default_ttl
        self._cache: OrderedDict[str, tuple[float, str]] = OrderedDict()

    @staticmethod
    def make_key(model: str, prompt: str, kwargs: dict[str, Any]) -> str:
        """Create a deterministic SHA-256 cache key from request parameters."""
        filtered_kwargs = {
            k: v for k, v in kwargs.items() if k not in ("bypass_cache", "timeout")
        }
        sorted_repr = sorted((str(k), str(v)) for k, v in filtered_kwargs.items())
        raw = f"{model}:{prompt}:{sorted_repr}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def get(self, key: str) -> str | None:
        """Retrieve unexpired cached response or return None."""
        now = time.time()
        if key in self._cache:
            exp, val = self._cache[key]
            if now < exp:
                self._cache.move_to_end(key)
                return val
            del self._cache[key]
        return None

    def set(self, key: str, val: str, ttl: float | None = None) -> None:
        """Store response with TTL and enforce LRU maxsize."""
        now = time.time()
        exp = now + (ttl if ttl is not None else self.default_ttl)
        if key in self._cache:
            self._cache.move_to_end(key)
        self._cache[key] = (exp, val)
        if len(self._cache) > self.maxsize:
            self._cache.popitem(last=False)

    def clear(self) -> None:
        """Flush the cache."""
        self._cache.clear()


# Global response cache singleton
llm_cache = LLMResponseCache(maxsize=500, default_ttl=1800.0)

# Global shared HTTP client for connection reuse
_shared_client: httpx.AsyncClient | None = None


def get_shared_client() -> httpx.AsyncClient:
    """Obtain or initialize the persistent httpx.AsyncClient with connection pooling."""
    global _shared_client
    if _shared_client is None or _shared_client.is_closed:
        _shared_client = httpx.AsyncClient(
            limits=httpx.Limits(
                max_keepalive_connections=20,
                max_connections=50,
                keepalive_expiry=60.0,
            ),
            timeout=httpx.Timeout(60.0, connect=10.0),
        )
    return _shared_client


async def close_shared_client() -> None:
    """Gracefully close the persistent HTTP client on shutdown."""
    global _shared_client
    if _shared_client is not None and not _shared_client.is_closed:
        await _shared_client.aclose()
        _shared_client = None


# Module-level cooldown map: model_name -> monotonic timestamp when model may be retried
_model_cooldowns: dict[str, float] = {}


def clear_model_cooldowns() -> None:
    """Clear per-model circuit-breaker cooldowns (useful in tests)."""
    _model_cooldowns.clear()


def _parse_fallback_models(raw: str | list[str] | None) -> list[str]:
    """Parse fallback model names from a comma-separated string or list."""
    if not raw:
        return []
    if isinstance(raw, str):
        return [m.strip() for m in raw.split(",") if m.strip()]
    return [m.strip() for m in raw if isinstance(m, str) and m.strip()]


def _is_in_cooldown(model_name: str) -> bool:
    """Return True if ``model_name`` recently failed and is still cooling down."""
    until = _model_cooldowns.get(model_name, 0.0)
    if until and time.monotonic() < until:
        return True
    if until:
        _model_cooldowns.pop(model_name, None)
    return False


def _mark_cooldown(model_name: str, seconds: float) -> None:
    """Temporarily skip a failing/slow Gemini model to keep response times fast."""
    if seconds > 0:
        _model_cooldowns[model_name] = time.monotonic() + seconds


class GeminiProvider(AIProvider):
    """AI provider backed exclusively by the Google Gemini API.

    Tries ``model`` first (default ``gemini-4-helium``), then each model in
    ``fallback_models`` (default ``gemini-4-hydrogen,gemini-3.5-flash-lite``).
    """

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        fallback_models: str | list[str] | None = None,
        timeout: float | None = None,
        cooldown_seconds: float | None = None,
    ):
        self.api_key = settings.GEMINI_API_KEY if api_key is None else api_key
        self.model = model or settings.GEMINI_MODEL
        raw_fallbacks = (
            settings.GEMINI_FALLBACK_MODELS
            if fallback_models is None
            else fallback_models
        )
        self.fallback_models = _parse_fallback_models(raw_fallbacks)
        self.timeout = (
            float(getattr(settings, "GEMINI_TIMEOUT_SECONDS", 12.0))
            if timeout is None
            else float(timeout)
        )
        self.fast_model_timeout = float(
            getattr(settings, "GEMINI_FAST_MODEL_TIMEOUT_SECONDS", 20.0)
        )
        self.cooldown_seconds = (
            float(getattr(settings, "GEMINI_COOLDOWN_SECONDS", 180.0))
            if cooldown_seconds is None
            else float(cooldown_seconds)
        )

        # Observability fields updated by health_check() and generate()
        self.last_used_provider: str | None = "gemini"
        self.last_used_model: str | None = None

    @property
    def model_chain(self) -> list[str]:
        """Ordered, deduplicated list of Gemini models to attempt."""
        chain: list[str] = []
        for candidate in [self.model, *self.fallback_models]:
            name = candidate.strip()
            if name and name not in chain:
                chain.append(name)
        return chain

    def _timeout_for_model(
        self,
        model_name: str,
        explicit_timeout: float | None,
        is_last_gemini: bool,
    ) -> float:
        """Keep slow primary attempts bounded so fallbacks finish quickly."""
        if explicit_timeout is not None:
            return explicit_timeout
        if is_last_gemini or "flash-lite" in model_name.lower():
            return max(self.timeout, self.fast_model_timeout)
        return self.timeout

    # ------------------------------------------------------------------
    # AIProvider interface
    # ------------------------------------------------------------------

    async def health_check(self) -> bool:
        """Verify Gemini API reachability and that at least one chain model is listed."""
        if not self.api_key:
            logger.warning("GEMINI_API_KEY is not set — Gemini provider is unavailable.")
            self.last_used_model = None
            return False

        try:
            client = get_shared_client()
            headers = {"x-goog-api-key": self.api_key}
            response = await client.get(
                _GEMINI_MODELS_URL,
                params={"pageSize": 1000},
                headers=headers,
                timeout=10.0,
            )
            if response.status_code == 200:
                available = {
                    m.get("name", "").removeprefix("models/")
                    for m in response.json().get("models", [])
                }
                matched = [m for m in self.model_chain if m in available]
                if matched or not available:
                    healthy_model = next(
                        (m for m in matched if not _is_in_cooldown(m)),
                        matched[0] if matched else self.model,
                    )
                    self.last_used_provider = "gemini"
                    self.last_used_model = healthy_model
                    logger.debug(
                        "Gemini API is reachable (active chain model: %s).",
                        self.last_used_model,
                    )
                    return True
                logger.warning(
                    "Gemini API reachable, but none of %s are listed.",
                    self.model_chain,
                )
            else:
                logger.warning(
                    "Gemini API returned status %d during health check: %s",
                    response.status_code,
                    response.text[:200],
                )
        except httpx.ConnectError:
            logger.warning("Cannot connect to Gemini API.")
        except httpx.TimeoutException:
            logger.warning("Timeout connecting to Gemini API.")
        except Exception as exc:
            logger.error("Unexpected error checking Gemini health: %s", exc)

        self.last_used_model = None
        return False

    async def _generate_with_model(
        self,
        model_name: str,
        payload: dict[str, Any],
        call_timeout: float,
    ) -> str:
        """Execute a single generateContent call against one Gemini model."""
        url = _GEMINI_GENERATE_URL.format(model=model_name)
        client = get_shared_client()
        headers = {"x-goog-api-key": self.api_key}
        response = await client.post(
            url,
            json=payload,
            headers=headers,
            timeout=call_timeout,
        )

        # If a specific model rejects responseMimeType with HTTP 400, retry once without it
        if (
            response.status_code == 400
            and "responseMimeType" in payload.get("generationConfig", {})
        ):
            retry_payload = {
                **payload,
                "generationConfig": {
                    k: v
                    for k, v in payload["generationConfig"].items()
                    if k != "responseMimeType"
                },
            }
            response = await client.post(
                url,
                json=retry_payload,
                headers=headers,
                timeout=call_timeout,
            )

        if response.status_code == 429:
            raise RuntimeError(
                f"Gemini model '{model_name}' rate limit exceeded (HTTP 429)."
            )
        if response.status_code in (401, 403):
            raise PermissionError(
                "Gemini API key is invalid or lacks permission. "
                "Check GEMINI_API_KEY in your environment variables."
            )
        if response.status_code == 404:
            raise RuntimeError(
                f"Gemini model '{model_name}' is unavailable or not found (HTTP 404)."
            )
        if response.status_code == 503:
            raise RuntimeError(
                f"Gemini model '{model_name}' is temporarily unavailable (HTTP 503)."
            )

        response.raise_for_status()
        data = response.json()

        candidates = data.get("candidates", [])
        if not candidates:
            raise RuntimeError(
                f"Gemini model '{model_name}' returned no candidates in the response."
            )

        parts = candidates[0].get("content", {}).get("parts", [])
        # Exclude internal reasoning ("thought") parts from Gemini thinking models
        result = "".join(
            p.get("text", "") for p in parts if not p.get("thought")
        ).strip()

        if not result:
            raise RuntimeError(
                f"Gemini model '{model_name}' returned an empty response."
            )

        return result

    async def generate(self, prompt: str, **kwargs: Any) -> str:
        """Generate a response trying Gemini models in configured fallback order.

        Args:
            prompt: The input prompt (sent as a single ``user`` turn).
            **kwargs: Accepts ``bypass_cache``, ``timeout``, ``system_prompt``,
                ``format`` (``"json"`` enables native Gemini JSON mode),
                ``options`` (forwards ``temperature`` / ``num_predict``), and
                ``generation_config`` (dict) for Gemini-specific overrides.

        Returns:
            The generated text response.

        Raises:
            ConnectionError: If GEMINI_API_KEY is missing or all Gemini models timed out / were unreachable.
            RuntimeError: If Gemini returns non-recoverable errors across all models.
        """
        if not self.api_key:
            raise ConnectionError(
                "GEMINI_API_KEY is not configured. Set GEMINI_API_KEY in your environment variables."
            )

        bypass_cache = bool(kwargs.pop("bypass_cache", False))
        explicit_timeout = kwargs.pop("timeout", None)
        system_prompt = kwargs.get("system_prompt")

        # Check in-memory cache
        cache_key = None
        if not bypass_cache:
            cache_key = llm_cache.make_key(
                f"gemini:{':'.join(self.model_chain)}", prompt, kwargs
            )
            cached_val = llm_cache.get(cache_key)
            if cached_val is not None:
                logger.debug(
                    "LLM cache hit for Gemini chain %s (0ms response)",
                    self.model_chain,
                )
                return cached_val

        # Map shared generation options cleanly to Gemini generationConfig
        raw_options = kwargs.get("options") if isinstance(kwargs.get("options"), dict) else {}
        requested_temp = raw_options.get("temperature")
        requested_max_tokens = raw_options.get("num_predict")
        is_json_mode = str(kwargs.get("format", "")).lower() == "json"

        default_generation_config: dict[str, Any] = {
            "temperature": float(requested_temp) if requested_temp is not None else 0.2,
            "topP": 0.9,
            "maxOutputTokens": (
                min(4096, max(512, int(requested_max_tokens)))
                if requested_max_tokens is not None
                else 2500
            ),
        }
        if is_json_mode:
            default_generation_config["responseMimeType"] = "application/json"

        generation_config = dict(default_generation_config)
        if "generation_config" in kwargs and isinstance(
            kwargs["generation_config"], dict
        ):
            generation_config.update(kwargs.pop("generation_config"))
        else:
            kwargs.pop("generation_config", None)

        system_instruction = {
            "parts": [
                {
                    "text": (
                        str(system_prompt).strip()
                        if system_prompt
                        else DEFAULT_SYSTEM_PROMPT
                    )
                }
            ]
        }

        payload: dict[str, Any] = {
            "systemInstruction": system_instruction,
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": prompt}],
                }
            ],
            "generationConfig": generation_config,
        }

        errors: list[str] = []
        had_connection_error = False

        chain = self.model_chain
        non_cooled = [m for m in chain if not _is_in_cooldown(m)]
        active_chain = non_cooled or sorted(chain, key=lambda m: _model_cooldowns.get(m, 0.0))
        skipped = [m for m in chain if m not in active_chain]
        if skipped:
            logger.debug(
                "Skipping cooled-down Gemini model(s) %s; trying %s first.",
                skipped,
                active_chain,
            )

        for idx, model_name in enumerate(active_chain):
            is_last_gemini = idx == len(active_chain) - 1
            call_timeout = self._timeout_for_model(
                model_name, explicit_timeout, is_last_gemini
            )
            try:
                t0 = time.monotonic()
                result = await self._generate_with_model(
                    model_name=model_name,
                    payload=payload,
                    call_timeout=call_timeout,
                )
                elapsed = time.monotonic() - t0
                _model_cooldowns.pop(model_name, None)
                self.last_used_provider = "gemini"
                self.last_used_model = model_name
                if model_name != self.model:
                    logger.info(
                        "Succeeded using Gemini fallback '%s' in %.2fs (primary '%s' unavailable/cooling down).",
                        model_name,
                        elapsed,
                        self.model,
                    )
                else:
                    logger.debug("Gemini '%s' responded in %.2fs.", model_name, elapsed)
                if cache_key and result:
                    llm_cache.set(cache_key, result)
                return result

            except PermissionError as exc:
                raise RuntimeError(str(exc)) from exc
            except httpx.ConnectError:
                had_connection_error = True
                _mark_cooldown(model_name, self.cooldown_seconds)
                msg = f"Cannot connect to Gemini API for model '{model_name}'."
                errors.append(msg)
                logger.warning("%s Cooling down %.0fs & trying next Gemini model...", msg, self.cooldown_seconds)
            except httpx.TimeoutException:
                had_connection_error = True
                _mark_cooldown(model_name, self.cooldown_seconds)
                msg = f"Gemini model '{model_name}' timed out after {call_timeout:.1f}s."
                errors.append(msg)
                logger.warning("%s Cooling down %.0fs & trying next Gemini model...", msg, self.cooldown_seconds)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in (429, 503):
                    _mark_cooldown(model_name, min(self.cooldown_seconds, 30.0))
                elif exc.response.status_code >= 500 or exc.response.status_code == 404:
                    _mark_cooldown(model_name, self.cooldown_seconds)
                msg = (
                    f"Gemini model '{model_name}' failed with status "
                    f"{exc.response.status_code}: {exc.response.text[:200]}"
                )
                errors.append(msg)
                logger.warning("%s Trying next Gemini model...", msg)
            except RuntimeError as exc:
                err_text = str(exc)
                if "503" in err_text or "429" in err_text:
                    _mark_cooldown(model_name, min(self.cooldown_seconds, 30.0))
                elif "404" in err_text:
                    _mark_cooldown(model_name, self.cooldown_seconds)
                errors.append(err_text)
                logger.warning("%s Trying next Gemini model...", err_text)
            except Exception as exc:
                msg = f"Gemini model '{model_name}' error: {exc}"
                errors.append(msg)
                logger.warning("%s Trying next Gemini model...", msg)

        summary = "All Gemini models unavailable: " + (" | ".join(errors) or "No Gemini models configured.")
        if had_connection_error:
            raise ConnectionError(summary)
        raise RuntimeError(summary)

    async def transcribe_audio(
        self, audio_bytes: bytes, mime_type: str = "audio/webm"
    ) -> str:
        """Transcribe recorded interview audio via Gemini multimodal inlineData."""
        if not self.api_key:
            raise ConnectionError(
                "GEMINI_API_KEY is not configured. Set GEMINI_API_KEY in your environment variables."
            )
        if not audio_bytes:
            return ""

        clean_mime = (mime_type or "audio/webm").split(";")[0].strip().lower()
        if clean_mime.startswith("video/webm"):
            clean_mime = "audio/webm"
        if not clean_mime:
            clean_mime = "audio/webm"

        audio_b64 = base64.b64encode(audio_bytes).decode("ascii")
        payload: dict[str, Any] = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {
                            "text": (
                                "Transcribe the candidate's spoken interview answer accurately into clean plain text. "
                                "Return ONLY the verbatim transcript with natural punctuation and capitalization—no commentary, "
                                "labels, or markdown. If the audio contains no intelligible speech, return an empty string."
                            )
                        },
                        {
                            "inlineData": {
                                "mimeType": clean_mime,
                                "data": audio_b64,
                            }
                        },
                    ],
                }
            ],
            "generationConfig": {
                "temperature": 0.0,
                "maxOutputTokens": 2048,
            },
        }

        chain = self.model_chain
        non_cooled = [m for m in chain if not _is_in_cooldown(m)]
        active_chain = non_cooled or sorted(chain, key=lambda m: _model_cooldowns.get(m, 0.0))

        errors: list[str] = []
        had_connection_error = False

        for model_name in active_chain:
            try:
                t0 = time.monotonic()
                result = await self._generate_with_model(
                    model_name=model_name,
                    payload=payload,
                    call_timeout=20.0,
                )
                elapsed = time.monotonic() - t0
                _model_cooldowns.pop(model_name, None)
                self.last_used_provider = "gemini"
                self.last_used_model = model_name
                logger.info(
                    "Transcribed audio with Gemini '%s' in %.2fs (%d bytes).",
                    model_name,
                    elapsed,
                    len(audio_bytes),
                )
                return result.strip()
            except PermissionError as exc:
                raise RuntimeError(str(exc)) from exc
            except httpx.ConnectError:
                had_connection_error = True
                _mark_cooldown(model_name, self.cooldown_seconds)
                msg = f"Cannot connect to Gemini API for audio model '{model_name}'."
                errors.append(msg)
                logger.warning("%s Trying next Gemini model...", msg)
            except httpx.TimeoutException:
                had_connection_error = True
                _mark_cooldown(model_name, self.cooldown_seconds)
                msg = f"Gemini audio model '{model_name}' timed out."
                errors.append(msg)
                logger.warning("%s Trying next Gemini model...", msg)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in (429, 503):
                    _mark_cooldown(model_name, min(self.cooldown_seconds, 30.0))
                elif exc.response.status_code >= 500 or exc.response.status_code == 404:
                    _mark_cooldown(model_name, self.cooldown_seconds)
                msg = (
                    f"Gemini audio model '{model_name}' failed with status "
                    f"{exc.response.status_code}: {exc.response.text[:200]}"
                )
                errors.append(msg)
                logger.warning("%s Trying next Gemini model...", msg)
            except RuntimeError as exc:
                err_text = str(exc)
                if "returned an empty response" in err_text.lower():
                    _model_cooldowns.pop(model_name, None)
                    self.last_used_provider = "gemini"
                    self.last_used_model = model_name
                    return ""
                if "503" in err_text or "429" in err_text:
                    _mark_cooldown(model_name, min(self.cooldown_seconds, 30.0))
                elif "404" in err_text:
                    _mark_cooldown(model_name, self.cooldown_seconds)
                errors.append(err_text)
                logger.warning("%s Trying next Gemini model...", err_text)
            except Exception as exc:
                msg = f"Gemini audio model '{model_name}' error: {exc}"
                errors.append(msg)
                logger.warning("%s Trying next Gemini model...", msg)

        summary = "All Gemini models unavailable for transcription: " + (
            " | ".join(errors) or "No Gemini models configured."
        )
        if had_connection_error:
            raise ConnectionError(summary)
        raise RuntimeError(summary)

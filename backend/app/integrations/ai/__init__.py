# app.integrations.ai
"""
AI provider package — Google Gemini only.

Usage
-----
Import ``get_ai_provider`` everywhere you need an AI backend:

    from app.integrations.ai import get_ai_provider

    provider = get_ai_provider()          # GeminiProvider (ordered model fallback chain)
    result   = await provider.generate(prompt)
"""

from app.integrations.ai.base import AIProvider
from app.integrations.ai.gemini import GeminiProvider


def get_active_provider_label() -> str:
    """Return the human-readable name of the active AI provider."""
    return "Gemini"


def get_ai_provider() -> AIProvider:
    """Return the configured Gemini AI provider instance."""
    return GeminiProvider()


__all__ = ["AIProvider", "GeminiProvider", "get_active_provider_label", "get_ai_provider"]

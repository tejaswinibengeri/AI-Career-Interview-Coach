"""
Health check endpoint — verifies database and Google Gemini AI connectivity.
"""

import logging

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db
from app.core.config import settings
from app.integrations.ai import get_ai_provider
from app.schemas.common import APIResponse, HealthData

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get(
    "/health",
    response_model=APIResponse[HealthData],
    summary="Service health check",
    description="Returns the health status of the API, database, and Google Gemini AI service.",
)
async def health_check(db: AsyncSession = Depends(get_db)) -> APIResponse[HealthData]:
    """Check connectivity to all dependent services."""

    # --- Database check ---
    db_status = "connected"
    try:
        await db.execute(text("SELECT 1"))
    except Exception as exc:
        logger.error("Database health check failed: %s", exc)
        db_status = "unavailable"

    # --- Google Gemini AI check ---
    ai_status = "unavailable"
    ai_model_name = settings.GEMINI_MODEL
    ai_fallback_chain: list[str] = []
    try:
        provider = get_ai_provider()
        if hasattr(provider, "model_chain"):
            ai_model_name = provider.model
            ai_fallback_chain = [f"gemini:{m}" for m in provider.model_chain]
        if await provider.health_check():
            ai_status = "connected"
            if getattr(provider, "last_used_model", None):
                ai_model_name = provider.last_used_model
    except Exception as exc:
        logger.warning("Gemini AI health check failed: %s", exc)

    # --- Overall status ---
    overall = "healthy" if db_status == "connected" else "degraded"

    health_data = HealthData(
        status=overall,
        version=settings.APP_VERSION,
        database=db_status,
        ai=ai_status,
        ai_provider="gemini",
        ai_model=ai_model_name,
        ai_fallback_chain=ai_fallback_chain,
    )

    return APIResponse[HealthData](
        status="success",
        data=health_data,
        message="Service is healthy" if overall == "healthy" else "Service is degraded",
    )

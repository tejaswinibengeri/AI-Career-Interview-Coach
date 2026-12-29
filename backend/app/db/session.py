"""
Async SQLAlchemy engine and session factory.
"""

from collections.abc import AsyncGenerator
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings

db_url = settings.DATABASE_URL
engine_kwargs: dict = {"echo": settings.DEBUG}
if not db_url.startswith("sqlite"):
    parts = urlsplit(db_url)
    host = (parts.hostname or "").lower()
    raw_params = parse_qsl(parts.query, keep_blank_values=True)
    require_ssl = any(
        (k.lower() == "ssl" and v.lower() in ("require", "true", "1"))
        or (k.lower() == "sslmode" and v.lower() in ("require", "verify-full", "verify-ca"))
        for k, v in raw_params
    ) or any(
        domain in host for domain in ("neon.tech", "supabase.co", "supabase.com", "render.com")
    )

    clean_params = [
        (k, v)
        for k, v in raw_params
        if k.lower() not in ("ssl", "sslmode", "channel_binding")
    ]
    db_url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(clean_params), parts.fragment))

    engine_kwargs.update({
        "pool_pre_ping": True,
        "pool_size": 5,
        "max_overflow": 10,
    })
    if require_ssl:
        engine_kwargs["connect_args"] = {"ssl": "require"}

# Async engine — used by the running application
engine = create_async_engine(
    db_url,
    **engine_kwargs,
)

# Session factory
async_session_factory = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def get_async_session() -> AsyncGenerator[AsyncSession, None]:
    """Yield an async database session (for FastAPI Depends)."""
    async with async_session_factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()

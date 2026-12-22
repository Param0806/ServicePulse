from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import settings


# The engine manages connections to PostgreSQL and can reuse them between requests.
engine = create_async_engine(
    settings.database_url,
    pool_pre_ping=True,
)

# The session factory creates a separate session for each unit of database work.
SessionFactory = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def get_db_session() -> AsyncIterator[AsyncSession]:
    """Open a database session for one request, then close it automatically."""
    async with SessionFactory() as session:
        yield session

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select

from app.database import SessionFactory
from app.logging_config import configure_logging
from app.models import Check

logger = logging.getLogger("servicepulse.retention")
RETENTION_DAYS = 30
BATCH_SIZE = 5000
RUN_INTERVAL_SECONDS = 24 * 60 * 60


async def delete_old_checks() -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)
    deleted_total = 0
    async with SessionFactory() as session:
        while True:
            batch_ids = select(Check.id).where(Check.checked_at < cutoff).limit(BATCH_SIZE)
            result = await session.execute(delete(Check).where(Check.id.in_(batch_ids)))
            await session.commit()
            deleted = result.rowcount or 0
            deleted_total += deleted
            if deleted < BATCH_SIZE:
                break
    logger.info("retention_complete deleted_checks=%s cutoff=%s", deleted_total, cutoff.isoformat())
    return deleted_total


async def run_retention() -> None:
    configure_logging()
    while True:
        try:
            await delete_old_checks()
        except Exception:
            logger.exception("retention_failed")
        await asyncio.sleep(RUN_INTERVAL_SECONDS)


if __name__ == "__main__":
    asyncio.run(run_retention())

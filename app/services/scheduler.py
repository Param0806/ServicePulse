import time
from dataclasses import dataclass
from pathlib import Path

from redis.asyncio import Redis


SCHEDULE_KEY = "schedule:endpoints"
LUA_DIR = Path(__file__).resolve().parent.parent / "lua"

_CLAIM_SOURCE = (LUA_DIR / "claim_due.lua").read_text()
_RESCHEDULE_SOURCE = (LUA_DIR / "reschedule.lua").read_text()


async def claim_due(redis: Redis, key: str, now: int, batch: int, lease: int) -> list[str]:
    script = redis.register_script(_CLAIM_SOURCE)
    return [str(value) for value in await script(keys=[key], args=[now, batch, lease])]


async def reschedule(redis: Redis, key: str, endpoint_id: str, lease_score: int, next_run: int) -> bool:
    script = redis.register_script(_RESCHEDULE_SOURCE)
    return bool(await script(keys=[key], args=[endpoint_id, lease_score, next_run]))


@dataclass(frozen=True)
class EndpointClaim:
    endpoint_id: str
    lease_score: int


class EndpointScheduler:
    def __init__(self, redis: Redis) -> None:
        self.redis = redis
        self.claim_script = redis.register_script((LUA_DIR / "claim_due.lua").read_text())
        self.reschedule_script = redis.register_script((LUA_DIR / "reschedule.lua").read_text())

    async def claim_due(
        self, batch_size: int = 20, lease_seconds: int = 60
    ) -> list[EndpointClaim]:
        now = int(time.time())
        endpoint_ids = await self.claim_script(
            keys=[SCHEDULE_KEY], args=[now, batch_size, lease_seconds]
        )
        lease_score = now + lease_seconds
        return [EndpointClaim(str(endpoint_id), lease_score) for endpoint_id in endpoint_ids]

    async def reschedule(
        self, endpoint_id: str, expected_lease_score: int, next_run: int
    ) -> bool:
        result = await self.reschedule_script(
            keys=[SCHEDULE_KEY],
            args=[endpoint_id, expected_lease_score, next_run],
        )
        return bool(result)

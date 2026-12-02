import asyncio
from collections import defaultdict, deque
from contextlib import asynccontextmanager
import time
from typing import AsyncIterator
import uuid

from app.config import settings

try:
    import redis.asyncio as aioredis
except Exception:  # pragma: no cover
    aioredis = None

_RELEASE_LOCK_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""


class RedisGovernanceGuard:
    """
    v2 分布式并发治理层：
    - 分布式幂等锁（SET NX EX + Lua 原子释放），防高并发下同一审批单同时穿透
    - 滑动窗口限流（Redis Sorted Set）
    未配置 REDIS_URL 或 Redis 暂不可达时，自动平滑回退本地 asyncio.Lock / 内存窗口。
    """

    def __init__(self) -> None:
        self._client = None
        self._backend = "memory"
        self._local_locks: dict[str, asyncio.Lock] = {}
        self._local_buckets: dict[str, deque[float]] = defaultdict(deque)

    async def init(self) -> str:
        if not settings.redis_url or aioredis is None:
            self._backend = "memory"
            return self._backend
        try:
            client = aioredis.from_url(settings.redis_url, decode_responses=True, socket_connect_timeout=2.0)
            await client.ping()
            self._client = client
            self._backend = "redis"
        except Exception:
            self._client = None
            self._backend = "memory"
        return self._backend

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    @property
    def backend(self) -> str:
        return self._backend

    @asynccontextmanager
    async def distributed_lock(
        self,
        resource_key: str,
        ttl_sec: int = 15,
        wait_timeout_sec: float = 8.0,
    ) -> AsyncIterator[bool]:
        """对关键写操作（如同一 approval_id 审批/退款）加分布式互斥锁。"""
        if self._client is None:
            lock = self._local_locks.setdefault(resource_key, asyncio.Lock())
            async with lock:
                yield True
            return

        lock_key = f"opspilot:lock:{resource_key}"
        token = uuid.uuid4().hex
        deadline = time.monotonic() + wait_timeout_sec
        acquired = False

        while time.monotonic() < deadline:
            ok = await self._client.set(lock_key, token, nx=True, ex=ttl_sec)
            if ok:
                acquired = True
                break
            await asyncio.sleep(0.03)

        if not acquired:
            yield False
            return

        try:
            yield True
        finally:
            try:
                await self._client.eval(_RELEASE_LOCK_LUA, 1, lock_key, token)
            except Exception:
                pass

    async def check_rate_limit(
        self,
        client_ip: str,
        limit: int = 25,
        window_sec: int = 60,
    ) -> tuple[bool, int]:
        """返回 (是否放行, 当前窗口请求数)。"""
        now = time.time()
        if self._client is None:
            q = self._local_buckets[client_ip]
            while q and now - q[0] > window_sec:
                q.popleft()
            if len(q) >= limit:
                return False, len(q)
            q.append(now)
            return True, len(q)

        key = f"opspilot:rl:{client_ip}"
        member = f"{now:.6f}-{uuid.uuid4().hex[:6]}"
        pipe = self._client.pipeline()
        pipe.zremrangebyscore(key, 0, now - window_sec)
        pipe.zcard(key)
        _, current_count = await pipe.execute()
        if int(current_count) >= limit:
            return False, int(current_count)

        pipe2 = self._client.pipeline()
        pipe2.zadd(key, {member: now})
        pipe2.expire(key, window_sec + 5)
        await pipe2.execute()
        return True, int(current_count) + 1


redis_guard = RedisGovernanceGuard()

"""
Fixed window rate limiting per client IP, stored in Redis.

Fails open if Redis is unavailable, so that an outage there does not stop
compliance checks. Authentication still applies.
"""

import asyncio
import logging
import socket
import time
from typing import Optional, Tuple

import redis.asyncio as aioredis
from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from ..config import settings
from ..services import metrics

logger = logging.getLogger("clarium.ratelimit")

# Path prefix to (max requests, window seconds).
RATE_LIMITS = {
    "/kyc/submit": (10, 60),
    "/kyc/upload": (5, 60),
    "/aml/check": (100, 60),
}
DEFAULT_LIMIT = (200, 60)
EXEMPT_PATHS = ("/health", "/metrics", "/docs", "/redoc", "/openapi.json")

_redis: Optional[aioredis.Redis] = None


def _get_redis() -> aioredis.Redis:
    global _redis
    if _redis is None:
        _redis = aioredis.from_url(
            settings.redis_url, decode_responses=True, socket_timeout=1
        )
    return _redis


def _bucket(path: str) -> Tuple[str, Tuple[int, int]]:
    """Group by rule, so path parameters cannot be used to get fresh quotas."""
    for prefix, limit in RATE_LIMITS.items():
        if path == prefix or path.startswith(prefix + "/"):
            return prefix, limit
    return "default", DEFAULT_LIMIT


async def _client_ip(request: Request) -> str:
    peer = request.client.host if request.client else "unknown"
    forwarded = request.headers.get("X-Real-IP")
    if not forwarded:
        return peer
    for host in settings.trusted_proxies:
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(
                host, None, type=socket.SOCK_STREAM
            )
        except OSError:
            continue
        if peer in {info[4][0] for info in infos}:
            return forwarded
    return peer


class RateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        request.state.client_ip = await _client_ip(request)
        if request.method == "OPTIONS" or request.url.path in EXEMPT_PATHS:
            return await call_next(request)

        bucket, (max_requests, window) = _bucket(request.url.path)
        now = int(time.time())
        key = f"clarium:rl:{request.state.client_ip}:{bucket}:{now // window}"
        try:
            client = _get_redis()
            count = await client.incr(key)
            if count == 1:
                await client.expire(key, window * 2)
        except Exception as error:
            logger.error("Rate limit Redis error: %s", error)
            metrics.REDIS_ERRORS.inc()
            count = 0

        if count > max_requests:
            metrics.RATE_LIMITED.inc()
            retry_after = window - (now % window)
            return JSONResponse(
                status_code=429,
                headers={"Retry-After": str(retry_after)},
                content={
                    "detail": {
                        "error": "rate_limit_exceeded",
                        "message": f"Limit is {max_requests} per {window}s",
                        "retry_after": retry_after,
                    }
                },
            )
        return await call_next(request)

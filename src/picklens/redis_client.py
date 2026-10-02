from redis.asyncio import Redis

SOCKET_TIMEOUT_S = 330.0
CONNECT_TIMEOUT_S = 5.0


def connect(url: str) -> Redis:
    return Redis.from_url(url, socket_timeout=SOCKET_TIMEOUT_S, socket_connect_timeout=CONNECT_TIMEOUT_S)

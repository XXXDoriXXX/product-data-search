from pds.config import Settings
from pds.redis_client import SOCKET_TIMEOUT_S, connect


def test_socket_timeout_outlasts_the_longest_fetch_queue_wait() -> None:
    settings = Settings()
    longest_queue_wait = settings.fetch_timeout_s * 4 + 60
    client = connect("redis://localhost:1/0")
    assert client.connection_pool.connection_kwargs["socket_timeout"] == SOCKET_TIMEOUT_S
    assert SOCKET_TIMEOUT_S > longest_queue_wait

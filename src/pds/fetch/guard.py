import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

IPV4 = 4

Resolver = Callable[[str], Awaitable[list[str]]]
AddressCheck = Callable[[ipaddress.IPv4Address | ipaddress.IPv6Address], bool]


class UnsafeUrl(ValueError):
    pass


async def resolve_host(host: str) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return sorted({str(info[4][0]) for info in infos})


def is_public(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return address.is_global


@dataclass(frozen=True)
class PinnedTarget:
    url: str
    host: str
    port: int
    addresses: list[str]

    def curl_resolve(self) -> list[str]:
        return [f"{self.host}:{self.port}:{address}" for address in self.addresses]


class AddressPolicy:
    def __init__(self, resolver: Resolver = resolve_host, allowed: AddressCheck = is_public) -> None:
        self._resolver = resolver
        self._allowed = allowed

    async def pin(self, url: str) -> PinnedTarget:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise UnsafeUrl("only absolute http(s) URLs can be opened")
        host = parts.hostname
        port = parts.port or (443 if parts.scheme == "https" else 80)
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            literal = None
        if literal is not None:
            addresses = [str(literal)]
        else:
            try:
                addresses = await self._resolver(host)
            except OSError as exc:
                raise UnsafeUrl(f"host {host} does not resolve") from exc
        if not addresses:
            raise UnsafeUrl(f"host {host} does not resolve")
        parsed = [ipaddress.ip_address(value) for value in addresses]
        if not all(self._allowed(address) for address in parsed):
            raise UnsafeUrl("URLs pointing to private, local or reserved addresses are not allowed")
        ipv4 = [str(address) for address in parsed if address.version == IPV4]
        return PinnedTarget(url=url, host=host, port=port, addresses=ipv4 or addresses)

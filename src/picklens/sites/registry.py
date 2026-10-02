import importlib
import pkgutil
from functools import lru_cache

from picklens.sites import adapters as adapters_package
from picklens.sites.base import SiteAdapter

GENERIC_ADAPTER = SiteAdapter()


class AdapterRegistry:
    def __init__(self, adapters: list[SiteAdapter]) -> None:
        self._adapters = sorted(adapters, key=lambda a: len(a.domain), reverse=True)

    def all(self) -> list[SiteAdapter]:
        return list(self._adapters)

    def for_url(self, url: str) -> SiteAdapter:
        for adapter in self._adapters:
            if adapter.matches(url):
                return adapter
        return GENERIC_ADAPTER

    def for_domain(self, domain: str) -> SiteAdapter | None:
        return next((a for a in self._adapters if a.domain == domain), None)


def discover_adapters() -> list[SiteAdapter]:
    found: list[SiteAdapter] = []
    for module_info in pkgutil.iter_modules(adapters_package.__path__):
        module = importlib.import_module(f"{adapters_package.__name__}.{module_info.name}")
        adapter = getattr(module, "ADAPTER", None)
        if isinstance(adapter, SiteAdapter):
            found.append(adapter)
    return found


@lru_cache
def get_adapter_registry() -> AdapterRegistry:
    return AdapterRegistry(discover_adapters())

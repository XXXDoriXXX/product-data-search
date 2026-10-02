import re
from typing import ClassVar
from urllib.parse import urlsplit

from picklens.domain import ExtractedRecord, FetchRequest, FetchResult, Intent
from picklens.fetch.base import FetchClient
from picklens.sites.adapters.whirlpool import ListingSearchAdapter, parse_product

HOST = "https://www.indesit.ua"
PRODUCT_PATH_RE = re.compile(r"^/(?:uk|ru)_UA/i/([a-z0-9-]+)/(f\d+)$")
CATEGORY_PATHS = (
    "/uk_UA/pobutova-tehnika/pral-ni-mashini/pral-ni-mashini",
    "/uk_UA/pobutova-tehnika/holodil-niki/holodil-niki",
    "/uk_UA/pobutova-tehnika/posudomijni-mashini/posudomijni-mashini",
    "/uk_UA/pobutova-tehnika/tehnika-dlya-kuhni/duhovi-shafi",
    "/uk_UA/pobutova-tehnika/tehnika-dlya-kuhni/varil-ni-poverhni",
    "/uk_UA/pobutova-tehnika/tehnika-dlya-kuhni/pliti",
    "/uk_UA/pobutova-tehnika/holodil-niki/morozil-niki",
)


def canonical_url(url: str) -> str:
    match = PRODUCT_PATH_RE.match(urlsplit(url).path)
    return f"{HOST}/uk_UA/i/{match.group(1)}/{match.group(2)}" if match else url


class IndesitAdapter(ListingSearchAdapter):
    domain = "indesit.ua"
    host = HOST
    category_paths = CATEGORY_PATHS
    searchable_for: ClassVar[frozenset[Intent]] = frozenset({Intent.SPECS, Intent.ALL})

    def is_product_url(self, url: str) -> bool:
        return self.matches(url) and PRODUCT_PATH_RE.match(urlsplit(url).path) is not None

    def product_request(self, url: str) -> FetchRequest:
        return FetchRequest(url=canonical_url(url))

    async def extract(self, url: str, page: FetchResult, fetch: FetchClient) -> ExtractedRecord | None:
        record = parse_product(url, page.body, "adapter:indesit:css", "Indesit") if page.ok else None
        return record if record is not None else await super().extract(url, page, fetch)


ADAPTER = IndesitAdapter()

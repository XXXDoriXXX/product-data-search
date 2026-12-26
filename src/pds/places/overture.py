import re
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from typing import Any

import duckdb
import httpx
import yaml

from pds.places.categories import CategoryCatalog
from pds.places.geo import Box
from pds.places.models import OVERTURE

BUCKET = "overturemaps-us-west-2"
REGION = "us-west-2"
RELEASES_URL = f"https://{BUCKET}.s3.{REGION}.amazonaws.com/?list-type=2&prefix=release/&delimiter=/"
RELEASE_RE = re.compile(r"<Prefix>release/([\d.-]+)/</Prefix>")
LEAST_CONFIDENCE = 0.4
ROWS_AT_ONCE = 2000
MEMORY = "1GB"
SOCIAL_SITES = ("facebook", "instagram")
QUERY = """
select id, names.primary, list_prepend(taxonomy.primary, list_reverse(taxonomy.hierarchy)),
       taxonomy.alternates, phones, websites, socials, addresses[1].freeform, addresses[1].locality,
       bbox.ymin, bbox.xmin
from read_parquet(?)
where bbox.ymin between ? and ? and bbox.xmin between ? and ? and addresses[1].country = ?
  and names.primary is not null and confidence >= ?
  and coalesce(operating_status, 'open') != 'permanently_closed'
"""


async def newest_release(client: httpx.AsyncClient) -> str:
    response = await client.get(RELEASES_URL)
    releases = RELEASE_RE.findall(response.raise_for_status().text)
    if not releases:
        raise ValueError("no Overture release is listed")
    return f"s3://{BUCKET}/release/{max(releases)}/theme=places/type=place/*"


class Kinds:
    def __init__(self, category_ids: dict[str, list[str]], catalog: CategoryCatalog) -> None:
        self._tags = {
            kind: catalog.by_id(category_id).tags
            for category_id, kinds in category_ids.items()
            for kind in kinds
        }

    def tags(self, kinds: list[str | None] | None, alternates: list[str] | None) -> dict[str, str]:
        main = next((self._tags[kind] for kind in kinds or [] if kind in self._tags), {})
        others = [self._tags[kind] for kind in alternates or [] if kind in self._tags]
        return {key: value for tags in [*others[::-1], main] for key, value in tags.items()}


@lru_cache
def get_kinds(path: Path, catalog: CategoryCatalog) -> Kinds:
    return Kinds(yaml.safe_load(path.read_text("utf-8")), catalog)


def _site_of(url: str) -> str:
    return next((site for site in SOCIAL_SITES if f"{site}.com/" in url.lower()), "website")


def _place(row: tuple[Any, ...], kinds: Kinds) -> dict[str, Any]:
    number, name, main, alternates, phones, websites, socials, street, city, lat, lng = row
    contacts = {f"contact:{_site_of(url)}": url for url in [*(websites or []), *(socials or [])][::-1] if url}
    known = {"name": name, "phone": next(iter(phones or []), None), "addr:full": street, "addr:city": city}
    return {
        "place_id": f"{OVERTURE}/{number}",
        "lat": round(lat, 6),
        "lng": round(lng, 6),
        "tags": {**kinds.tags(main, alternates), **contacts, **{k: v for k, v in known.items() if v}},
    }


def read_places(files: str, country: str, box: Box, kinds: Kinds) -> Iterator[dict[str, Any]]:
    south, west, north, east = box
    with duckdb.connect() as reader:
        reader.execute(f"set memory_limit = '{MEMORY}'")
        reader.execute("set enable_progress_bar = false")
        if files.startswith("s3://"):
            reader.execute("install httpfs")
            reader.execute("load httpfs")
            reader.execute(f"set s3_region = '{REGION}'")
        found = reader.execute(QUERY, [files, south, north, west, east, country, LEAST_CONFIDENCE])
        while rows := found.fetchmany(ROWS_AT_ONCE):
            for row in rows:
                yield _place(row, kinds)

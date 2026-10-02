import gzip
from pathlib import Path

from picklens.mocks import FixtureFetchClient

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "sites"


def fixture_text(domain: str, name: str) -> str:
    path = FIXTURES / domain / name
    raw = path.read_bytes()
    if path.suffix == ".gz":
        raw = gzip.decompress(raw)
    return raw.decode("utf-8")


def fixture_client(domain: str, mapping: dict[str, str | tuple[int, str]]) -> FixtureFetchClient:
    pages: dict[str, str | Path | tuple[int, str]] = {}
    for url, entry in mapping.items():
        if isinstance(entry, tuple):
            pages[url] = (entry[0], fixture_text(domain, entry[1]))
        else:
            pages[url] = fixture_text(domain, entry)
    return FixtureFetchClient(pages)

import gzip
from pathlib import Path

from pds.mocks import FixtureFetchClient

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "sites"


def fixture_text(domain: str, name: str) -> str:
    path = FIXTURES / domain / name
    raw = path.read_bytes()
    if path.suffix == ".gz":
        raw = gzip.decompress(raw)
    return raw.decode("utf-8")


def fixture_client(domain: str, mapping: dict[str, str]) -> FixtureFetchClient:
    return FixtureFetchClient({url: fixture_text(domain, name) for url, name in mapping.items()})

import hashlib
import secrets
import time
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import select, update

from picklens.db.models import ApiKey
from picklens.db.session import Database

KEY_PREFIX = "pl_"
FINGERPRINT_CHARS = 12
CACHE_TTL_S = 10.0
ADMIN_NAME = "admin"


def key_hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def fingerprint(key: str) -> str:
    return key_hash(key)[:FINGERPRINT_CHARS]


def new_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


class KeyStore:
    def __init__(self, database: Callable[[], Database | None], admin_keys: list[str]) -> None:
        self._database = database
        self._admin_fingerprints = {fingerprint(key) for key in admin_keys}
        self._names: dict[str, str] = {}
        self._loaded_at = 0.0

    def invalidate(self) -> None:
        self._loaded_at = 0.0

    async def _refresh(self) -> None:
        if time.monotonic() - self._loaded_at < CACHE_TTL_S:
            return
        database = self._database()
        if database is None:
            return
        async with database.session() as session:
            rows = await session.execute(
                select(ApiKey.key_hash, ApiKey.name).where(ApiKey.revoked_at.is_(None))
            )
            self._names = {str(h): str(n) for h, n in rows.all()}
        self._loaded_at = time.monotonic()

    async def user_name(self, key: str) -> str | None:
        await self._refresh()
        return self._names.get(key_hash(key))

    async def names_by_fingerprint(self) -> dict[str, str]:
        database = self._database()
        names = dict.fromkeys(self._admin_fingerprints, ADMIN_NAME)
        if database is None:
            return names
        async with database.session() as session:
            rows = await session.execute(select(ApiKey.key_hash, ApiKey.name))
            names.update({str(h)[:FINGERPRINT_CHARS]: str(n) for h, n in rows.all()})
        return names

    async def create(self, name: str) -> str:
        database = self._database()
        if database is None:
            raise RuntimeError("database is not ready")
        key = new_key()
        async with database.session() as session:
            session.add(ApiKey(name=name, key_hash=key_hash(key), prefix=key[: len(KEY_PREFIX) + 4]))
        self.invalidate()
        return key

    async def revoke(self, key_id: int) -> None:
        database = self._database()
        if database is None:
            raise RuntimeError("database is not ready")
        async with database.session() as session:
            await session.execute(
                update(ApiKey)
                .where(ApiKey.id == key_id, ApiKey.revoked_at.is_(None))
                .values(revoked_at=datetime.now(UTC))
            )
        self.invalidate()

    async def all(self) -> list[ApiKey]:
        database = self._database()
        if database is None:
            return []
        async with database.session() as session:
            return list((await session.execute(select(ApiKey).order_by(ApiKey.id.desc()))).scalars())

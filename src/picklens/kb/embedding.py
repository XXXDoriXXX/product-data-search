import hashlib
import math
import re
from typing import Protocol

from picklens.db.models import EMBEDDING_DIM
from picklens.identity.normalizer import fold

_TOKEN_RE = re.compile(r"[0-9A-Za-zА-Яа-яІіЇїЄєҐґ]+")


class Embedder(Protocol):
    dimensions: int

    def embed(self, text: str) -> list[float]: ...


class HashingEmbedder:
    def __init__(self, dimensions: int = EMBEDDING_DIM, ngram_sizes: tuple[int, ...] = (3, 4, 5)) -> None:
        self.dimensions = dimensions
        self._ngram_sizes = ngram_sizes

    def _features(self, text: str) -> list[str]:
        features: list[str] = []
        for token in _TOKEN_RE.findall(fold(text)):
            features.append(f"w:{token}")
            padded = f"^{token}$"
            for size in self._ngram_sizes:
                features.extend(f"c:{padded[i : i + size]}" for i in range(max(1, len(padded) - size + 1)))
        return features

    def embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dimensions
        for feature in self._features(text):
            digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
            bucket = int.from_bytes(digest[:4], "little") % self.dimensions
            sign = 1.0 if digest[4] & 1 else -1.0
            vector[bucket] += sign
        norm = math.sqrt(sum(v * v for v in vector))
        return [v / norm for v in vector] if norm else vector

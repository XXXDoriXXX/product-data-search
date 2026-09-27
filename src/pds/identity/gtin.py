import re

_DIGITS_RE = re.compile(r"\D")
VALID_LENGTHS = frozenset({8, 12, 13, 14})


def normalize_gtin(value: str | int | None) -> str | None:
    if value is None:
        return None
    digits = _DIGITS_RE.sub("", str(value))
    if len(digits) not in VALID_LENGTHS or not is_valid_gtin(digits):
        return None
    return digits.zfill(14)


def is_valid_gtin(digits: str) -> bool:
    if not digits.isdigit() or len(digits) not in VALID_LENGTHS or set(digits) == {"0"}:
        return False
    body, check = digits[:-1], int(digits[-1])
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return (10 - total % 10) % 10 == check


def normalize_gtins(values: list[str] | None) -> set[str]:
    result: set[str] = set()
    for value in values or []:
        normalized = normalize_gtin(value)
        if normalized:
            result.add(normalized)
    return result

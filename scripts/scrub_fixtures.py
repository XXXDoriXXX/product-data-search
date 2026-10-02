import argparse
import gzip
import re
from pathlib import Path

PERSONAL_KEYS = (
    "author",
    "author_name",
    "authorName",
    "user_name",
    "username",
    "userName",
    "first_name",
    "last_name",
    "full_name",
    "nickname",
    "customer_name",
    "reviewer",
)
REPLACEMENTS = {"phone": "+380 (00) 000-00-00", "email": "user@example.com"}
NAME_PLACEHOLDER = "Reviewer"
_KEY_VALUE = re.compile(
    r'(?P<head>(?P<q>\\?")(?P<key>' + "|".join(PERSONAL_KEYS + tuple(REPLACEMENTS)) + r")(?P=q)\s*:\s*(?P=q))"
    r"(?P<value>(?:(?!(?P=q)).){1,80}?)(?P<tail>(?P=q))"
)
_PHONE = re.compile(r"(?<![\d/])(?:\+?38)?\(?0\d{2}\)?[\s-]?\d{3}[\s-]?\d{2}[\s-]?\d{2}(?![\d/])")
PHONE_PLACEHOLDER = "+380 00 000 00 00"
SHOP_EMAIL_DOMAINS = ("comfy.ua", "eldorado.ua", "rozetka.com.ua", "allo.ua", "moyo.ua", "foxtrot.com.ua")


def _replace(match: re.Match[str]) -> str:
    key, value = match.group("key"), match.group("value")
    if key == "email" and value.endswith(SHOP_EMAIL_DOMAINS):
        return match.group(0)
    replacement = REPLACEMENTS.get(key, NAME_PLACEHOLDER)
    return f"{match.group('head')}{replacement}{match.group('tail')}"


def scrub(text: str, phones: bool) -> str:
    text = _KEY_VALUE.sub(_replace, text)
    return _PHONE.sub(PHONE_PLACEHOLDER, text) if phones else text


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Remove reviewer names, phones and emails from recorded fixtures"
    )
    parser.add_argument("paths", nargs="+", type=Path)
    parser.add_argument("--phones", action="store_true", help="Also mask free-text phone numbers")
    args = parser.parse_args()
    for root in args.paths:
        files = [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.is_file())
        for path in files:
            compressed = path.suffix == ".gz"
            raw = gzip.decompress(path.read_bytes()) if compressed else path.read_bytes()
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                continue
            cleaned = scrub(text, args.phones)
            if cleaned == text:
                continue
            data = cleaned.encode("utf-8")
            path.write_bytes(gzip.compress(data, mtime=0) if compressed else data)
            print(f"scrubbed {path}")


if __name__ == "__main__":
    main()

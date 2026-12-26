import re
import unicodedata

WORD_RE = re.compile(r"\w+", re.U)
REGION_RE = re.compile(
    r"[\w'’-]+\s+(?:обл\w*\.?|район\w*|р-н|громад\w*|oblast|region|district|raion)|(?:woj\.|województwo)\s+[\w-]+",
    re.I,
)
ENDING_RE = re.compile(r"(?:[аеиіоуяюєьйыэaeiouy]{1,2})$")
SHORTEST_STEM = 3
MAX_LENGTH_GAP = 3


def words(text: str) -> list[str]:
    plain = "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))
    return WORD_RE.findall(plain.replace("ł", "l").replace("'", "").replace("’", ""))


def stem(word: str) -> str:
    cut = ENDING_RE.sub("", word)
    return cut if len(cut) >= SHORTEST_STEM else word


def same_word(asked: str, found: str) -> bool:
    root = stem(asked)
    if len(root) < SHORTEST_STEM or len(asked) <= SHORTEST_STEM:
        return asked == found
    return found.startswith(root) and len(found) - len(asked) <= MAX_LENGTH_GAP


def mentions(text: str, phrase: str) -> bool:
    return has_words(words(text), words(phrase))


def has_words(found: list[str], asked: list[str]) -> bool:
    return bool(asked) and all(any(same_word(a, f) for f in found) for a in asked)


def mentions_city(text: str, names: list[str]) -> bool:
    without_regions = REGION_RE.sub(" ", text)
    return any(mentions(without_regions, name) for name in names)

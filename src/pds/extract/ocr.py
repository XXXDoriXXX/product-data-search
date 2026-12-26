import asyncio
import contextlib
import os
import shutil
from itertools import pairwise
from statistics import median
from typing import NamedTuple

from pds.extract.image_size import pixels
from pds.observability import get_logger

log = get_logger(__name__)

IMAGE_MAGIC = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"RIFF")
MIN_IMAGE_BYTES = 20_000
MAX_IMAGE_BYTES = 15_000_000
MAX_PIXELS = 40_000_000
MAX_SECONDS = 20.0
MAX_READERS = 2
ONE_COLUMN_OF_LINES = "4"
LANGUAGES = {"uk": "ukr+eng", "pl": "pol+eng", "ru": "rus+eng", "en": "eng"}
DEFAULT_LANGUAGES = "ukr+eng"

WORD_CELLS = 12
MIN_CONFIDENCE = 30
COLUMN_GAP_HEIGHTS = 0.8

_readers = asyncio.Semaphore(MAX_READERS)


class _Word(NamedTuple):
    left: int
    width: int
    height: int
    confidence: float
    text: str


def is_image(content: bytes) -> bool:
    return content.startswith(IMAGE_MAGIC)


def ocr_languages(page_language: str | None) -> str:
    return LANGUAGES.get((page_language or "")[:2].lower(), DEFAULT_LANGUAGES)


def text_with_columns(table: str) -> str:
    lines: dict[tuple[str, ...], list[_Word]] = {}
    for record in table.splitlines()[1:]:
        cells = record.split("\t")
        if len(cells) == WORD_CELLS and cells[-1].strip():
            word = _Word(int(cells[6]), int(cells[8]), int(cells[9]), float(cells[10]), cells[-1].strip())
            if word.confidence >= MIN_CONFIDENCE:
                lines.setdefault(tuple(cells[1:5]), []).append(word)
    return "\n".join(_line(words) for words in lines.values())


def _line(words: list[_Word]) -> str:
    gap = median(word.height for word in words) * COLUMN_GAP_HEIGHTS
    text = words[0].text
    for left, right in pairwise(words):
        text += ("\t" if right.left - left.left - left.width > gap else " ") + right.text
    return text


async def image_text(content: bytes, languages: str) -> str:
    program = shutil.which("tesseract")
    if program is None:
        log.warning("tesseract_is_not_installed")
        return ""
    if not MIN_IMAGE_BYTES <= len(content) <= MAX_IMAGE_BYTES:
        return ""
    size = pixels(content)
    if size is None or size > MAX_PIXELS:
        log.info("image_size_refused", pixels=size)
        return ""
    async with _readers:
        reader = await asyncio.create_subprocess_exec(
            program,
            *("stdin", "stdout", "-l", languages, "--psm", ONE_COLUMN_OF_LINES, "tsv"),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env={**os.environ, "OMP_THREAD_LIMIT": "1"},
        )
        try:
            output, _ = await asyncio.wait_for(reader.communicate(content), MAX_SECONDS)
            return text_with_columns(output.decode("utf-8", "ignore"))
        except TimeoutError:
            log.info("image_took_too_long", size=len(content))
            return ""
        finally:
            with contextlib.suppress(ProcessLookupError):
                reader.kill()
            await reader.wait()

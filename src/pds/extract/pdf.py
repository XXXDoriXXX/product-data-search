import io
import time

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from pds.observability import get_logger

log = get_logger(__name__)

PDF_MAGIC = b"%PDF-"
MAX_PDF_CHARS = 200_000
MAX_PDF_SECONDS = 20.0


def pdf_text(content: bytes) -> str:
    deadline = time.monotonic() + MAX_PDF_SECONDS
    parts: list[str] = []
    size = 0
    try:
        for page in PdfReader(io.BytesIO(content)).pages:
            text = page.extract_text()
            parts.append(text)
            size += len(text)
            if size > MAX_PDF_CHARS or time.monotonic() > deadline:
                break
    except (PyPdfError, ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError) as exc:
        log.info("pdf_partly_read", pages=len(parts), error=f"{type(exc).__name__}: {exc}")
    return "\n\n".join(parts).strip()

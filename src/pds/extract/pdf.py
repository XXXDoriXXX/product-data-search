import asyncio
import contextlib
import io
import resource
import sys

from pypdf import PdfReader

from pds.observability import get_logger

log = get_logger(__name__)

PDF_MAGIC = b"%PDF-"
MAX_PDF_BYTES = 30_000_000
MAX_PDF_CHARS = 200_000
MAX_PDF_SECONDS = 20.0
MAX_PDF_MEMORY = 768 * 1024 * 1024
MAX_PDF_READERS = 2

_readers = asyncio.Semaphore(MAX_PDF_READERS)


async def pdf_text(content: bytes) -> str:
    if len(content) > MAX_PDF_BYTES:
        return ""
    async with _readers:
        reader = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "pds.extract.pdf",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            return await asyncio.wait_for(_exchange(reader, content), MAX_PDF_SECONDS)
        except TimeoutError:
            log.info("pdf_took_too_long", size=len(content))
            return ""
        finally:
            with contextlib.suppress(ProcessLookupError):
                reader.kill()
            await reader.wait()


async def _exchange(reader: asyncio.subprocess.Process, content: bytes) -> str:
    output, _ = await reader.communicate(content)
    return output.decode("utf-8", "ignore")[:MAX_PDF_CHARS].strip()


def _print_text(content: bytes) -> None:
    size = 0
    for page in PdfReader(io.BytesIO(content)).pages:
        text = page.extract_text()[: MAX_PDF_CHARS - size]
        sys.stdout.buffer.write(text.encode("utf-8", "ignore") + b"\n\n")
        sys.stdout.buffer.flush()
        size += len(text)
        if size >= MAX_PDF_CHARS:
            return


if __name__ == "__main__":
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (MAX_PDF_MEMORY, MAX_PDF_MEMORY))
    _print_text(sys.stdin.buffer.read())

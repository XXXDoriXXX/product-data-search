import argparse
import asyncio
import json
from pathlib import Path

from picklens.config import get_settings
from picklens.domain import FetchRequest
from picklens.fetch.factory import build_cascade
from picklens.redis_client import connect
from picklens.registry import get_domain_registry


async def main(urls: list[str], out_dir: Path, min_level: int | None, capture_json: bool) -> None:
    settings = get_settings()
    redis = connect(settings.redis_url)
    cascade = build_cascade(settings, redis, get_domain_registry())
    await asyncio.to_thread(out_dir.mkdir, parents=True, exist_ok=True)
    try:
        for url in urls:
            request = FetchRequest(url=url, min_level=min_level, capture_json=capture_json)
            result = await cascade.fetch(request)
            name = url.split("://", 1)[1].replace("/", "_").replace("?", "_")[:150]
            (out_dir / f"{name}.html").write_text(result.body, encoding="utf-8")
            if result.captured_json:
                (out_dir / f"{name}.xhr.json").write_text(
                    json.dumps(result.captured_json, ensure_ascii=False, indent=1), encoding="utf-8"
                )
            print(
                json.dumps(
                    {
                        "url": url,
                        "status": result.status,
                        "level": result.level,
                        "ok": result.ok,
                        "bytes": len(result.body),
                        "attempts": result.attempts,
                        "xhr": len(result.captured_json),
                    },
                    ensure_ascii=False,
                )
            )
    finally:
        await cascade.close()
        await redis.aclose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Fetch pages through the cascade and save the bodies")
    parser.add_argument("urls", nargs="+")
    parser.add_argument("--out", type=Path, default=Path("reports/pages"))
    parser.add_argument("--min-level", type=int, default=None)
    parser.add_argument("--capture-json", action="store_true")
    args = parser.parse_args()
    asyncio.run(main(args.urls, args.out, args.min_level, args.capture_json))

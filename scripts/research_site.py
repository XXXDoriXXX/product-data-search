import argparse
import asyncio
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from picklens.domain import FetchRequest
from picklens.fetch.base import ProxySession
from picklens.fetch.levels import CurlCffiFetcher, PatchrightFetcher
from picklens.identity.normalizer import compact

PRICE_KEYS = re.compile(r'"(price|old_price|sell_price|priceValue|amount)"\s*:', re.I)
SPEC_KEYS = re.compile(r'"(characteristics|options|attributes|specs|properties|params|features)"\s*:', re.I)
MAX_SAVED_BODY = 400_000


def _slug(url: str) -> str:
    parts = urlsplit(url)
    return re.sub(r"[^0-9A-Za-z]+", "_", f"{parts.path}_{parts.query}").strip("_")[:90] or "root"


async def research(urls: list[str], model: str, out_dir: Path, verify_with_curl: bool) -> None:
    browser = PatchrightFetcher()
    curl = CurlCffiFetcher()
    direct = ProxySession("direct")
    token = compact(model) if model else ""
    await asyncio.to_thread(out_dir.mkdir, parents=True, exist_ok=True)
    summary: list[dict[str, object]] = []
    try:
        for index, url in enumerate(urls):
            result, _ = await browser.fetch(FetchRequest(url=url, capture_json=True), direct, None, 45)
            base = out_dir / f"{index:02d}_{_slug(url)}"
            await asyncio.to_thread(base.with_suffix(".html").write_text, result.body, "utf-8")
            responses = []
            for item in result.captured_json:
                body = str(item.get("body") or "")
                entry = {
                    "url": item["url"],
                    "method": item.get("method"),
                    "status": item.get("status"),
                    "post_data": item.get("post_data"),
                    "bytes": len(body),
                    "has_model": bool(token) and token in compact(body),
                    "has_price_keys": bool(PRICE_KEYS.search(body)),
                    "has_spec_keys": bool(SPEC_KEYS.search(body)),
                    "body": body[:MAX_SAVED_BODY],
                }
                if (
                    verify_with_curl
                    and item.get("method") == "GET"
                    and (entry["has_model"] or entry["has_price_keys"])
                ):
                    plain, _ = await curl.fetch(
                        FetchRequest(url=str(item["url"]), headers={"Accept": "application/json"}),
                        direct,
                        None,
                        20,
                    )
                    entry["curl_status"] = plain.status
                    entry["curl_ok"] = plain.ok and plain.body.lstrip().startswith(("{", "["))
                responses.append(entry)
            await asyncio.to_thread(
                base.with_suffix(".xhr.json").write_text,
                json.dumps(responses, ensure_ascii=False, indent=1),
                "utf-8",
            )
            summary.append(
                {
                    "url": url,
                    "status": result.status,
                    "ok": result.ok,
                    "error": result.error,
                    "html_bytes": len(result.body),
                    "html_has_model": bool(token) and token in compact(result.body),
                    "json_responses": [
                        {k: v for k, v in r.items() if k != "body"}
                        for r in responses
                        if r["has_model"] or r["has_price_keys"] or r["has_spec_keys"]
                    ],
                }
            )
    finally:
        await browser.close()
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Open pages in Patchright and record JSON XHR responses")
    parser.add_argument("urls", nargs="+")
    parser.add_argument("--model", default="")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--verify-with-curl", action="store_true")
    args = parser.parse_args()
    asyncio.run(research(args.urls, args.model, args.out, args.verify_with_curl))

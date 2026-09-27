import argparse
import asyncio
import json

from mcp import Client, StdioServerParameters


async def main(brand: str, model: str, api_url: str) -> None:
    params = StdioServerParameters(command="uv", args=["run", "pds-mcp", "--api-url", api_url])
    async with Client(params, read_timeout_seconds=300) as client:
        tools = sorted(t.name for t in (await client.list_tools()).tools)
        print(json.dumps({"tools": tools}))
        result = await client.call_tool("search_product", {"brand": brand, "model": model})
        answer = result.structured_content or json.loads(result.content[0].text)
        summary = {
            "product": (answer.get("product") or {}).get("canonical_id"),
            "confidence": answer.get("confidence"),
            "specs": len(answer.get("specs", [])),
            "disputed_specs": len(answer.get("disputed_specs", [])),
            "offers": len(answer.get("offers", [])),
            "reviews": len(answer.get("reviews", [])),
            "needs_judgment": len(answer.get("needs_judgment", [])),
            "served_from_cache": answer.get("freshness", {}).get("served_from_cache"),
            "total_cost_usd": answer.get("total_cost_usd"),
        }
        print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Launch pds-mcp over stdio like Claude Code does and call it"
    )
    parser.add_argument("brand")
    parser.add_argument("model")
    parser.add_argument("--api-url", default="http://localhost:8000")
    args = parser.parse_args()
    asyncio.run(main(args.brand, args.model, args.api_url))

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from pds.api.main import create_app
from pds.config import Settings
from pds.mcp_server import ApiBackend, build_server

BASELINE = Path(__file__).parent / "live_api.json"
IGNORED = frozenset({"title", "description", "default", "examples", "$defs"})


def _resolved(node: Any, root: dict[str, Any]) -> Any:
    if isinstance(node, list):
        return [_resolved(item, root) for item in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        target: Any = root
        for part in node["$ref"].removeprefix("#/").split("/"):
            target = target[part]
        return _resolved(target, root)
    kept = {}
    for key, value in node.items():
        if key == "properties":
            kept[key] = {name: _resolved(item, root) for name, item in value.items()}
        elif key not in IGNORED:
            kept[key] = _resolved(value, root)
    return kept


def _operation(spec: dict[str, Any], root: dict[str, Any]) -> dict[str, Any]:
    parameters = spec.get("parameters", [])
    body = spec.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema", {})
    return {
        "parameters": {
            "properties": {p["name"]: _resolved(p["schema"], root) for p in parameters},
            "required": [p["name"] for p in parameters if p.get("required")],
        },
        "body": _resolved(body, root),
        "responses": {
            status: _resolved(answer.get("content", {}).get("application/json", {}).get("schema", {}), root)
            for status, answer in spec["responses"].items()
            if status.startswith("2")
        },
    }


async def _tools() -> dict[str, Any]:
    tools = await build_server(ApiBackend("http://unused")).list_tools()
    return {
        tool.name: {
            "input": _resolved(tool.input_schema, tool.input_schema),
            "output": _resolved(tool.output_schema or {}, tool.output_schema or {}),
        }
        for tool in tools
    }


def current_interface() -> dict[str, Any]:
    root = create_app(Settings()).openapi()
    api = {
        f"{method.upper()} {path}": _operation(spec, root)
        for path, methods in root["paths"].items()
        for method, spec in methods.items()
        if path.startswith("/v1/")
    }
    return {"api": api, "mcp": asyncio.run(_tools())}


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else BASELINE
    target.write_text(json.dumps(current_interface(), ensure_ascii=False, indent=1, sort_keys=True) + "\n")

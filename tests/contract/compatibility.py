from typing import Any


def _broken_object(old: dict[str, Any], new: dict[str, Any], path: str, sent_by_client: bool) -> list[str]:
    before, after = set(old.get("required", [])), set(new.get("required", []))
    problems = [f"{path}: {name} is now required" for name in after - before if sent_by_client]
    problems += [f"{path}: {name} may now be missing" for name in before - after if not sent_by_client]
    for name, schema in old.get("properties", {}).items():
        if name not in new.get("properties", {}):
            problems.append(f"{path}: {name} is gone")
        else:
            problems += breaking_changes(schema, new["properties"][name], f"{path}.{name}", sent_by_client)
    return problems


def breaking_changes(old: Any, new: Any, path: str, sent_by_client: bool) -> list[str]:
    if not isinstance(old, dict) or not isinstance(new, dict):
        return [] if old == new else [f"{path}: {old!r} became {new!r}"]
    problems = _broken_object(old, new, path, sent_by_client)
    old_values, new_values = set(old.get("enum", [])), set(new.get("enum", []))
    lost = old_values - new_values if sent_by_client else new_values - old_values
    problems += [f"{path}: value {value!r} breaks clients" for value in lost]
    for key in (old.keys() | new.keys()) - {"required", "properties", "enum"}:
        if key == "items" and key in old and key in new:
            problems += breaking_changes(old[key], new[key], f"{path}[]", sent_by_client)
        elif key == "anyOf" and len(old.get(key, [])) == len(new.get(key, [])):
            for index, (a, b) in enumerate(zip(old[key], new[key], strict=True)):
                problems += breaking_changes(a, b, f"{path}|{index}", sent_by_client)
        elif old.get(key) != new.get(key):
            problems.append(f"{path}: {key} {old.get(key)!r} became {new.get(key)!r}")
    return problems


def broken_clients(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    problems = []
    for name, before in old["api"].items():
        after = new["api"].get(name)
        if after is None:
            problems.append(f"{name} is gone")
            continue
        problems += breaking_changes(before["parameters"], after["parameters"], f"{name} parameters", True)
        problems += breaking_changes(before["body"], after["body"], f"{name} body", True)
        for status, schema in before["responses"].items():
            if status not in after["responses"]:
                problems.append(f"{name} no longer answers {status}")
            else:
                problems += breaking_changes(schema, after["responses"][status], f"{name} answer", False)
    for name, before in old["mcp"].items():
        after = new["mcp"].get(name)
        if after is None:
            problems.append(f"tool {name} is gone")
            continue
        problems += breaking_changes(before["input"], after["input"], f"tool {name} input", True)
        problems += breaking_changes(before["output"], after["output"], f"tool {name} output", False)
    return problems

import json
import re
from typing import Any

NUXT_START_TEMPLATE = r"window\.{name}\s*=\s*\(function\(([^)]*)\)\s*\{{"
IDENT_RE = re.compile(r"[A-Za-z_$][\w$]*")
NUMBER_RE = re.compile(r"-?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
STRING_RE = re.compile(r'"(?:[^"\\]|\\.)*"', re.S)
JS_CONSTANTS: dict[str, Any] = {"true": True, "false": False, "null": None, "undefined": None}


class _Ref:
    __slots__ = ("name",)

    def __init__(self, name: str) -> None:
        self.name = name


class _JsParser:
    def __init__(self, text: str, pos: int) -> None:
        self.text = text
        self.pos = pos

    def peek(self) -> str:
        while self.pos < len(self.text) and self.text[self.pos] in " \t\r\n":
            self.pos += 1
        return self.text[self.pos] if self.pos < len(self.text) else ""

    def eat(self, token: str) -> None:
        self.peek()
        if not self.text.startswith(token, self.pos):
            raise ValueError(f"expected {token!r} at {self.pos}")
        self.pos += len(token)

    def match(self, pattern: re.Pattern[str]) -> str:
        self.peek()
        found = pattern.match(self.text, self.pos)
        if found is None:
            raise ValueError(f"unexpected token at {self.pos}")
        self.pos = found.end()
        return found.group(0)

    def items(self, close: str) -> list[Any]:
        values: list[Any] = []
        while self.peek() != close:
            values.append(self.value())
            if self.peek() == ",":
                self.pos += 1
        self.pos += 1
        return values

    def key(self) -> str:
        char = self.peek()
        if char == '"':
            return str(self.value())
        if char.isdigit():
            return self.match(NUMBER_RE)
        return self.match(IDENT_RE)

    def value(self) -> Any:
        char = self.peek()
        if char == "{":
            self.pos += 1
            obj: dict[str, Any] = {}
            while self.peek() != "}":
                name = self.key()
                self.eat(":")
                obj[name] = self.value()
                if self.peek() == ",":
                    self.pos += 1
            self.pos += 1
            return obj
        if char == "[":
            self.pos += 1
            return self.items("]")
        if char == '"':
            token = self.match(STRING_RE)[1:-1]
            token = re.sub(r"\\x([0-9a-fA-F]{2})", r"\\u00\1", token).replace("\\'", "'")
            return json.loads(f'"{token}"', strict=False)
        if char == "!":
            self.pos += 1
            return not self.value()
        if char.isdigit() or char in "-.":
            number = self.match(NUMBER_RE)
            return float(number) if any(c in number for c in ".eE") else int(number)
        name = self.match(IDENT_RE)
        if name in JS_CONSTANTS:
            return JS_CONSTANTS[name]
        if name == "void":
            self.value()
            return None
        if name == "new":
            if self.match(IDENT_RE) != "Date":
                raise ValueError(f"unsupported constructor at {self.pos}")
            self.eat("(")
            args = self.items(")")
            return args[0] if args else None
        if name == "Object" and self.text.startswith(".create(", self.pos):
            self.pos += len(".create(")
            self.items(")")
            return {}
        if name == "Array" and self.peek() == "(":
            self.pos += 1
            size = self.items(")")
            return [None] * int(size[0]) if size else []
        return _Ref(name)


def _resolve(value: Any, env: dict[str, Any], seen: set[int]) -> Any:
    if isinstance(value, _Ref):
        return env.get(value.name)
    if id(value) in seen:
        return value
    if isinstance(value, dict):
        seen.add(id(value))
        for k, v in value.items():
            value[k] = _resolve(v, env, seen)
    elif isinstance(value, list):
        seen.add(id(value))
        for i, v in enumerate(value):
            value[i] = _resolve(v, env, seen)
    return value


def _parse_nuxt(html: str, start: re.Match[str]) -> Any:
    params = [p.strip() for p in start.group(1).split(",") if p.strip()]
    parser = _JsParser(html, start.end())
    assignments: list[tuple[str, list[Any], Any]] = []
    while True:
        parser.peek()
        if html.startswith("return", parser.pos):
            parser.pos += len("return")
            break
        target = parser.match(IDENT_RE)
        path: list[Any] = []
        while parser.peek() in ("[", "."):
            if html[parser.pos] == "[":
                parser.pos += 1
                path.append(parser.value())
                parser.eat("]")
            else:
                parser.pos += 1
                path.append(parser.match(IDENT_RE))
        parser.eat("=")
        assignments.append((target, path, parser.value()))
        if parser.peek() == ";":
            parser.pos += 1
    result = parser.value()
    if parser.peek() == ";":
        parser.pos += 1
    parser.eat("}")
    parser.eat("(")
    env = dict(zip(params, parser.items(")"), strict=False))
    seen: set[int] = set()
    for name, path, raw in assignments:
        holder: Any = env.get(name)
        for step in path[:-1]:
            holder = holder[step]
        holder[path[-1]] = _resolve(raw, env, seen)
    return _resolve(result, env, seen)


def nuxt_state(html: str, global_name: str = "__NUXT__") -> dict[str, Any] | None:
    start = re.search(NUXT_START_TEMPLATE.format(name=re.escape(global_name)), html)
    if start is None:
        return None
    try:
        data = _parse_nuxt(html, start)
    except (ValueError, IndexError, KeyError, TypeError):
        return None
    return data if isinstance(data, dict) else None

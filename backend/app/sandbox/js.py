"""What the Sandbox's code readers need to behave exactly as the Next.js code they port:
JavaScript regular expressions, JSON.parse (with V8's error messages, which reach the
person reading the code), and a few value rules (length, String(), property access).

Regular expressions are written in JavaScript syntax and translated:
- `.` does not match a line terminator (\\n, \\r, U+2028, U+2029), as in JavaScript;
- `\\s` is JavaScript's set of spaces (Unicode spaces included);
- `^` and `$` are the start and end of the text, or of a line with the m flag
  (Python's `$` also matches before a final newline);
- `\\w`, `\\d`, `\\b` and the i flag are ASCII, as in JavaScript without the u flag."""

import math
import re
from collections.abc import Iterator
from functools import cache
from typing import Any

from app.export.js import UNDEFINED, truthy
from app.export.js import text as js_text

_WS = "\\t\\n\\x0b\\x0c\\r \\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000\\ufeff"
_LT = "\\n\\r\\u2028\\u2029"


@cache
def rx(pattern: str, flags: str = "") -> re.Pattern[str]:
    """A JavaScript regular expression (`flags` from "gim"; g is the caller's business)."""
    out: list[str] = []
    i, in_class, m = 0, False, "m" in flags
    while i < len(pattern):
        c = pattern[i]
        if c == "\\":
            n = pattern[i + 1]
            if n == "s":
                out.append(_WS if in_class else f"[{_WS}]")
            elif n == "S":
                out.append("\\S" if in_class else f"[^{_WS}]")
            else:
                out.append(c + n)
            i += 2
            continue
        if in_class:
            if c == "]":
                in_class = False
            out.append(c)
        elif c == "[":
            in_class = True
            out.append(c)
            if pattern[i + 1 : i + 2] == "^":
                out.append("^")
                i += 1
        elif c == ".":
            out.append(f"[^{_LT}]")
        elif c == "^":
            out.append(f"(?:(?<=[{_LT}])|\\A)" if m else "\\A")
        elif c == "$":
            out.append(f"(?=[{_LT}]|\\Z)" if m else "\\Z")
        else:
            out.append(c)
        i += 1
    return re.compile("".join(out), re.ASCII | (re.IGNORECASE if "i" in flags else 0))


def test(pattern: str, s: str, flags: str = "") -> bool:
    """/pattern/flags.test(s)."""
    return rx(pattern, flags).search(s) is not None


def match(pattern: str, s: str, flags: str = "") -> re.Match[str] | None:
    """s.match(/pattern/flags) without g: the first match."""
    return rx(pattern, flags).search(s)


def replace(pattern: str, s: str, repl: str, flags: str = "") -> str:
    """s.replace(/pattern/flags, repl): every match with g, else the first. `repl` may
    use $1..$9, as in JavaScript."""

    def sub(mo: re.Match[str]) -> str:
        return re.sub(r"\$(\d)", lambda d: mo.group(int(d.group(1))) or "", repl)

    return rx(pattern, flags).sub(sub, s, count=0 if "g" in flags else 1)


def split(pattern: str, s: str, flags: str = "") -> list[str]:
    """s.split(/pattern/)."""
    return rx(pattern, flags).split(s)


def group(mo: re.Match[str], n: int) -> str | None:
    return mo.group(n)


# ── values ──────────────────────────────────────────────────────────────────────────


def length(v: Any) -> Any:
    """v?.length: UTF-16 units of a string, items of a list, an object's "length"."""
    if isinstance(v, str):
        return len16(v)
    if isinstance(v, list):
        return len(v)
    if isinstance(v, dict):
        return v.get("length", UNDEFINED)
    return UNDEFINED


def len16(s: str) -> int:
    return len(s.encode("utf-16-le", "surrogatepass")) // 2


def kind(v: Any) -> str:
    return "null" if v is None else "undefined"


def prop(obj: Any, key: str) -> Any:
    """obj.key: a TypeError, worded as V8 words it, for null and undefined."""
    if obj is None or obj is UNDEFINED:
        raise TypeError(f"Cannot read properties of {kind(obj)} (reading '{key}')")
    if isinstance(obj, dict):
        return obj.get(key, UNDEFINED)
    if key == "length":
        return length(obj)
    return UNDEFINED


def opt(obj: Any, key: str) -> Any:
    """obj?.key."""
    return UNDEFINED if obj is None or obj is UNDEFINED else prop(obj, key)


def string(v: Any) -> str:
    """String(v), with undefined."""
    return "undefined" if v is UNDEFINED else js_text(v)


def join(items: list[Any], sep: str = ",") -> str:
    """items.join(sep): null and undefined are empty."""
    return sep.join("" if v is None or v is UNDEFINED else string(v) for v in items)


def lower(v: Any, expr: str) -> str:
    """v.toLowerCase(), with V8's errors when v is not a string (`expr` names v)."""
    if isinstance(v, str):
        return v.lower()
    if v is None or v is UNDEFINED:
        raise TypeError(f"Cannot read properties of {kind(v)} (reading 'toLowerCase')")
    raise TypeError(f"{expr}.toLowerCase is not a function")


def iterate(v: Any, expr: str) -> Iterator[Any]:
    """for (const x of v)."""
    if isinstance(v, list):
        return iter(v)
    if isinstance(v, str):
        return iter(v)
    raise TypeError(f"{expr} is not iterable")


def is_object(v: Any) -> bool:
    """typeof v === "object" (null included, as in JavaScript)."""
    return v is None or isinstance(v, (dict, list))


def defined(d: dict[str, Any]) -> dict[str, Any]:
    """An object as JSON.stringify sends it: keys holding undefined left out."""
    return {k: v for k, v in d.items() if v is not UNDEFINED}


def clean(v: Any) -> Any:
    """A value as JSON.stringify sends it: undefined left out of objects and null in
    arrays, and numbers that are not finite (1e400) null."""
    if isinstance(v, dict):
        return {k: clean(x) for k, x in v.items() if x is not UNDEFINED}
    if isinstance(v, list):
        return [None if x is UNDEFINED else clean(x) for x in v]
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return v


# ── JSON.parse ───────────────────────────────────────────────────────────────────────


class JsonError(SyntaxError):
    pass


_JSON_SPACE = " \t\n\r"
_CONTEXT = 10
# Sources V8 names whole rather than pointing into.
_SPECIAL = {"undefined", "NaN", "Infinity", "[object Object]"}


class _Parser:
    """JSON.parse, as V8 implements it, errors included: what a bad paste is told."""

    def __init__(self, s: str) -> None:
        self.s = s
        self.i = 0

    # Positions in messages are UTF-16 units, as V8 counts them.
    def _pos16(self, i: int) -> int:
        return len16(self.s[:i])

    def _at(self, template: str, i: int, where: str = " in JSON") -> JsonError:
        before = self.s[:i]
        line = before.count("\n") + 1
        col = len16(before[before.rfind("\n") + 1 :]) + 1
        return JsonError(f"{template}{where} at position {self._pos16(i)} (line {line} column {col})")

    def _unexpected(self, i: int) -> JsonError:
        if i >= len(self.s):
            return JsonError("Unexpected end of JSON input")
        ch = self.s[i]
        if ch in '"':
            return self._at("Unexpected string", i)
        if ch.isdigit() or ch == "-":
            return self._at("Unexpected number", i)
        src = self.s
        n, pos = len16(src), self._pos16(i)
        if n <= _CONTEXT * 2 + 1:
            return JsonError(f"Unexpected token '{ch}', \"{src}\" is not valid JSON")
        units = src.encode("utf-16-le", "surrogatepass")

        def sub(a: int, b: int) -> str:
            # Cut in UTF-16 units; half a surrogate pair stays, as V8 prints it.
            return units[a * 2 : b * 2].decode("utf-16-le", "surrogatepass")

        if pos < _CONTEXT:
            return JsonError(f"Unexpected token '{ch}', \"{sub(0, pos + _CONTEXT)}\"... is not valid JSON")
        if pos < n - _CONTEXT:
            return JsonError(
                f"Unexpected token '{ch}', ...\"{sub(pos - _CONTEXT, pos + _CONTEXT)}\"... is not valid JSON"
            )
        return JsonError(f"Unexpected token '{ch}', ...\"{sub(pos - _CONTEXT, n)}\" is not valid JSON")

    def _space(self) -> None:
        while self.i < len(self.s) and self.s[self.i] in _JSON_SPACE:
            self.i += 1

    def parse(self) -> Any:
        if self.s in _SPECIAL:
            raise JsonError(f'"{self.s}" is not valid JSON')
        self._space()
        v = self._value()
        self._space()
        if self.i < len(self.s):
            raise self._at("Unexpected non-whitespace character after JSON", self.i, where="")
        return v

    def _value(self) -> Any:
        s, i = self.s, self.i
        if i >= len(s):
            raise self._unexpected(i)
        c = s[i]
        if c == "{":
            return self._object()
        if c == "[":
            return self._array()
        if c == '"':
            return self._string()
        if c == "-" or "0" <= c <= "9":
            return self._number()
        for word, value in (("true", True), ("false", False), ("null", None)):
            if s.startswith(word, i):
                self.i += len(word)
                return value
            if s[i] == word[0]:
                # V8 reports the first character that breaks the literal.
                k = 0
                while i + k < len(s) and k < len(word) and s[i + k] == word[k]:
                    k += 1
                raise self._unexpected(i + k)
        raise self._unexpected(i)

    def _object(self) -> dict[str, Any]:
        self.i += 1
        out: dict[str, Any] = {}
        self._space()
        if self.i < len(self.s) and self.s[self.i] == "}":
            self.i += 1
            return out
        first = True
        while True:
            self._space()
            if self.i >= len(self.s) or self.s[self.i] != '"':
                raise self._at(
                    "Expected property name or '}'" if first else "Expected double-quoted property name", self.i
                )
            key = self._string()
            self._space()
            if self.i >= len(self.s) or self.s[self.i] != ":":
                if self.i >= len(self.s):
                    raise self._unexpected(self.i)
                raise self._at("Expected ':' after property name", self.i)
            self.i += 1
            self._space()
            out[key] = self._value()
            self._space()
            if self.i >= len(self.s):
                raise self._unexpected(self.i)
            if self.s[self.i] == ",":
                self.i += 1
                first = False
                continue
            if self.s[self.i] == "}":
                self.i += 1
                return out
            raise self._at("Expected ',' or '}' after property value", self.i)

    def _array(self) -> list[Any]:
        self.i += 1
        out: list[Any] = []
        self._space()
        if self.i < len(self.s) and self.s[self.i] == "]":
            self.i += 1
            return out
        while True:
            self._space()
            out.append(self._value())
            self._space()
            if self.i >= len(self.s):
                raise self._unexpected(self.i)
            if self.s[self.i] == ",":
                self.i += 1
                continue
            if self.s[self.i] == "]":
                self.i += 1
                return out
            raise self._at("Expected ',' or ']' after array element", self.i)

    _ESCAPES = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}

    def _string(self) -> str:
        s = self.s
        self.i += 1
        out: list[str] = []
        while True:
            if self.i >= len(s):
                raise self._at("Unterminated string", self.i)
            c = s[self.i]
            if c == '"':
                self.i += 1
                # 😀 is one character, as in a JavaScript string.
                return "".join(out).encode("utf-16-le", "surrogatepass").decode("utf-16-le", "surrogatepass")
            if c == "\\":
                if self.i + 1 >= len(s):
                    raise self._at("Unterminated string", self.i + 1)
                e = s[self.i + 1]
                if e in self._ESCAPES:
                    out.append(self._ESCAPES[e])
                    self.i += 2
                elif e == "u":
                    hexits = s[self.i + 2 : self.i + 6]
                    bad = next((k for k, h in enumerate(hexits) if h not in "0123456789abcdefABCDEF"), len(hexits))
                    if bad < 4:
                        raise self._at("Bad Unicode escape", self.i + 2 + bad)
                    out.append(chr(int(hexits, 16)))
                    self.i += 6
                else:
                    raise self._at("Bad escaped character", self.i + 1)
                continue
            if ord(c) < 0x20:
                raise self._at("Bad control character in string literal", self.i)
            out.append(c)
            self.i += 1

    def _number(self) -> int | float:
        s, start = self.s, self.i
        if s[self.i] == "-":
            self.i += 1
            if self.i >= len(s) or not s[self.i].isdigit() or not s[self.i].isascii():
                raise self._at("No number after minus sign", self.i)
        if s[self.i] == "0":
            self.i += 1
            if self.i < len(s) and "0" <= s[self.i] <= "9":
                raise self._at("Unexpected number", self.i)
        else:
            while self.i < len(s) and "0" <= s[self.i] <= "9":
                self.i += 1
        if self.i < len(s) and s[self.i] == ".":
            self.i += 1
            if self.i >= len(s) or not ("0" <= s[self.i] <= "9"):
                raise self._at("Unterminated fractional number", self.i)
            while self.i < len(s) and "0" <= s[self.i] <= "9":
                self.i += 1
        if self.i < len(s) and s[self.i] in "eE":
            self.i += 1
            if self.i < len(s) and s[self.i] in "+-":
                self.i += 1
            if self.i >= len(s) or not ("0" <= s[self.i] <= "9"):
                raise self._at("Exponent part is missing a number", self.i)
            while self.i < len(s) and "0" <= s[self.i] <= "9":
                self.i += 1
        return js_number(float(s[start : self.i]))


def js_number(f: float) -> int | float:
    """A JavaScript number as Python holds it: whole numbers as int, so they print as
    JavaScript prints them."""
    if math.isfinite(f) and f.is_integer() and abs(f) < 1e21:
        return int(f)
    return f


def json_parse(s: str) -> Any:
    """JSON.parse(s)."""
    return _Parser(s).parse()


__all__ = [
    "UNDEFINED",
    "JsonError",
    "clean",
    "defined",
    "is_object",
    "iterate",
    "join",
    "json_parse",
    "len16",
    "length",
    "lower",
    "match",
    "opt",
    "prop",
    "replace",
    "rx",
    "split",
    "string",
    "test",
    "truthy",
]

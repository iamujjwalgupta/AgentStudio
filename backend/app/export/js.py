"""JavaScript's rules for the few things ports of the Next.js app depend on:
JSON.stringify output, how a value reads inside a template string, truthiness
and Number(). Text produced in TypeScript and in Python must come out byte for
byte the same (exported packages, stored JSON), so these are kept exact rather
than approximately Pythonic.

A value missing from an object (JS `undefined`) is UNDEFINED here; None is `null`.
"""

import json
import math
import re
from typing import Any


class _Undefined:
    def __repr__(self) -> str:
        return "undefined"

    def __bool__(self) -> bool:
        return False


UNDEFINED: Any = _Undefined()


def get(obj: Any, key: str) -> Any:
    """obj?.key: UNDEFINED when obj is not an object or has no such key."""
    if isinstance(obj, dict) and key in obj:
        return obj[key]
    return UNDEFINED


def truthy(v: Any) -> bool:
    """JavaScript truthiness: empty lists and objects are true, 0 / "" / NaN false."""
    if v is None or v is UNDEFINED or v is False:
        return False
    if isinstance(v, bool):
        return True
    if isinstance(v, (int, float)):
        return v != 0 and not (isinstance(v, float) and math.isnan(v))
    if isinstance(v, str):
        return v != ""
    return True


def or_(*values: Any) -> Any:
    """a || b || c."""
    for v in values[:-1]:
        if truthy(v):
            return v
    return values[-1]


def nullish(*values: Any) -> Any:
    """a ?? b ?? c."""
    for v in values[:-1]:
        if v is not None and v is not UNDEFINED:
            return v
    return values[-1]


def num_str(n: float | int) -> str:
    """Number to string as JavaScript writes it (12, not 12.0)."""
    if isinstance(n, bool):
        return "true" if n else "false"
    if isinstance(n, float):
        if math.isnan(n):
            return "NaN"
        if math.isinf(n):
            return "Infinity" if n > 0 else "-Infinity"
        if n.is_integer() and abs(n) < 2**53:
            return str(int(n))
        return _js_float(n)
    return str(n)


def _js_float(n: float) -> str:
    """Number::toString (ECMAScript 6.1.6.1.20) from the shortest digits that round-trip,
    which Python's repr also finds: plain digits from 1e-6 up to 1e21, else 1.5e-7, 1e+21."""
    sign = "-" if n < 0 else ""
    mantissa, _, exp = repr(abs(n)).partition("e")
    whole, _, frac = mantissa.partition(".")
    digits = (whole + frac).lstrip("0") or "0"
    # The decimal point's place: n = 0.digits × 10^point.
    shift = int(exp) if exp else 0
    point = len(whole) + shift if whole != "0" else shift - (len(frac) - len(frac.lstrip("0")))
    digits = digits.rstrip("0") or "0"
    k = len(digits)
    if k <= point <= 21:
        return sign + digits + "0" * (point - k)
    if 0 < point <= 21:
        return sign + digits[:point] + "." + digits[point:]
    if -6 < point <= 0:
        return sign + "0." + "0" * -point + digits
    e = point - 1
    exponent = f"e{'+' if e >= 0 else '-'}{abs(e)}"
    return sign + digits[0] + ("." + digits[1:] if k > 1 else "") + exponent


def text(v: Any) -> str:
    """`${v}`: how a value reads inside a template string."""
    if v is UNDEFINED:
        return "undefined"
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return num_str(v)
    if isinstance(v, str):
        return v
    if isinstance(v, list):
        return ",".join("" if x is None or x is UNDEFINED else text(x) for x in v)
    return "[object Object]"


_NUMERIC = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")


def number(v: Any) -> float:
    """Number(v)."""
    if v is UNDEFINED:
        return math.nan
    if v is None or v is False:
        return 0.0
    if v is True:
        return 1.0
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        s = trim(v)
        if s == "":
            return 0.0
        if _NUMERIC.match(s):
            return float(s)
        if re.fullmatch(r"0[xX][0-9a-fA-F]+", s):
            return float(int(s, 16))
        if re.fullmatch(r"0[oO][0-7]+", s):
            return float(int(s[2:], 8))
        if re.fullmatch(r"0[bB][01]+", s):
            return float(int(s[2:], 2))
        if s in ("Infinity", "+Infinity"):
            return math.inf
        if s == "-Infinity":
            return -math.inf
        return math.nan
    if isinstance(v, list):
        if not v:
            return 0.0
        if len(v) == 1:
            return number(text(v[0]))
    return math.nan


def _jsonable(v: Any) -> Any:
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return None
        if v.is_integer() and abs(v) < 2**53:
            return int(v)
        return v
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items() if x is not UNDEFINED}
    if isinstance(v, (list, tuple)):
        return [None if x is UNDEFINED else _jsonable(x) for x in v]
    return v


_LONE_SURROGATE = re.compile("[\ud800-\udfff]")


class _JsEncoder(json.JSONEncoder):
    """Numbers written as JavaScript writes them (1e-7, 0.00005, 1e+21), not as Python's
    repr does (1e-07, 5e-05)."""

    def iterencode(self, o: Any, _one_shot: bool = False) -> Any:
        def floatstr(f: float) -> str:
            return num_str(f) if math.isfinite(f) else "null"

        make = json.encoder._make_iterencode  # type: ignore[attr-defined]
        return make(
            {} if self.check_circular else None,
            self.default,
            json.encoder.encode_basestring,
            self.indent,
            floatstr,
            self.key_separator,
            self.item_separator,
            self.sort_keys,
            self.skipkeys,
            _one_shot,
        )(o, 0)


def stringify(v: Any, indent: int | None = None) -> str:
    """JSON.stringify(v) or JSON.stringify(v, null, indent). A lone surrogate (half of an
    emoji cut in two) is written as its escape, \\udXXX, as JavaScript writes it, so the
    text stays valid to send and to store."""
    seps = (",", ":") if indent is None else (",", ": ")
    out = json.dumps(_jsonable(v), ensure_ascii=False, indent=indent, separators=seps, cls=_JsEncoder)
    return _LONE_SURROGATE.sub(lambda m: f"\\u{ord(m.group(0)):04x}", out)


# String.prototype.trim(): ECMAScript WhiteSpace and LineTerminator characters,
# which are not quite Python's str.strip() set (JS trims U+FEFF; Python trims
# U+001C-U+001F and U+0085).
_JS_SPACE = "\t\n\v\f\r                  　﻿"


def trim(s: str) -> str:
    """s.trim()."""
    return s.strip(_JS_SPACE)


def slice16(s: str, end: int) -> str:
    """s.slice(0, end): counted in UTF-16 code units, as JavaScript strings are. A
    surrogate pair cut in half leaves a lone surrogate, which becomes U+FFFD when
    the text is sent to the database, as in Node."""
    units = s.encode("utf-16-le", "surrogatepass")
    if len(units) <= end * 2:
        return s
    return units[: end * 2].decode("utf-16-le", "replace")

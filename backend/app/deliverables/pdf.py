"""A small PDF writer that lays out text and draws exactly as pdfkit 0.20 does, for the
result's PDF report: the same page flow, line breaks (Unicode line breaking, as the
linebreak package does it), kerned widths, ellipses, and the same drawing operators.
Only what the report uses is here. Font measurements and line-breaking classes come from
pdfkit and linebreak themselves (pdf_data.json, written by
tests/fixtures/make_deliverable_vectors.mjs).

Text is drawn in the PDF's built-in Helvetica faces, which cover Latin-1 and a few
Windows-1252 marks; the report removes anything else first (see files.pdf_text)."""

import json
import math
import re
import struct
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.export.js import num_str

_DATA = json.loads((Path(__file__).parent / "pdf_data.json").read_text(encoding="utf-8"))
FONTS: dict[str, dict[str, Any]] = _DATA["fonts"]
_CLASSES: dict[str, int] = _DATA["linebreak"]["classes"]
_PAIRS: list[list[int]] = _DATA["linebreak"]["pairs"]

KAPPA = 4.0 * ((math.sqrt(2) - 1.0) / 3.0)
SOFT_HYPHEN = "­"
HYPHEN = "-"


def number(n: float) -> str:
    """PDFObject.number, written as JavaScript writes a number."""
    if not -1e21 < n < 1e21:
        raise ValueError(f"unsupported number: {n}")
    return num_str(math.floor(n * 1e6 + 0.5) / 1e6)


def pdf_number(n: float) -> float:
    """PDFNumber: the largest single-precision float not above n."""
    r = struct.unpack("f", struct.pack("f", n))[0]
    if r <= n:
        return r
    bits = struct.unpack("I", struct.pack("f", n))[0]
    bits = bits + 1 if n <= 0 else bits - 1
    return struct.unpack("f", struct.pack("I", bits))[0]


# ── line breaking (the linebreak package) ─────────────────────────────────────────────

_AI, _AL, _SA, _SG, _XX, _CJ, _NS = 33, 12, 39, 40, 42, 35, 5
_BK, _CR, _LF, _NL, _SP, _WJ, _ZWJ, _HL, _HY, _BA, _RI = 34, 36, 37, 38, 41, 22, 31, 13, 16, 17, 28
_DI, _IN, _CI, _CP, _PR = 0, 1, 2, 3, 4


def _map_class(c: int) -> int:
    if c in (_AI, _SA, _SG, _XX):
        return _AL
    return _NS if c == _CJ else c


def _map_first(c: int) -> int:
    if c in (_LF, _NL):
        return _BK
    return _WJ if c == _SP else c


class _Break:
    def __init__(self, position: int, required: bool = False) -> None:
        self.position = position
        self.required = required


class LineBreaker:
    def __init__(self, s: str) -> None:
        self.s = s
        self.pos = 0
        self.last_pos = 0
        self.cur: int | None = None
        self.next: int | None = None
        self.lb8a = False
        self.lb21a = False
        self.lb30a = 0

    def _next_class(self) -> int:
        ch = self.s[self.pos]
        self.pos += 1
        return _map_class(_CLASSES.get(ch, _XX))

    def _simple(self) -> bool | None:
        if self.next == _SP:
            return False
        if self.next in (_BK, _LF, _NL):
            self.cur = _BK
            return False
        if self.next == _CR:
            self.cur = _CR
            return False
        return None

    def _pair(self, last: int) -> bool:
        should = False
        rule = _PAIRS[self.cur][self.next]  # type: ignore[index]
        if rule == _DI:
            should = True
        elif rule == _IN:
            should = last == _SP
        elif rule == _CI:
            should = last == _SP
            if not should:
                return False
        elif rule == _CP and last != _SP:
            return should
        if self.lb8a:
            should = False
        if self.lb21a and self.cur in (_HY, _BA):
            should = False
            self.lb21a = False
        else:
            self.lb21a = self.cur == _HL
        if self.cur == _RI:
            self.lb30a += 1
            if self.lb30a == 2 and self.next == _RI:
                should = True
                self.lb30a = 0
        else:
            self.lb30a = 0
        self.cur = self.next
        return should

    def next_break(self) -> _Break | None:
        if self.cur is None:
            first = self._next_class()
            self.cur = _map_first(first)
            self.next = first
            self.lb8a = first == _ZWJ
            self.lb30a = 0
        while self.pos < len(self.s):
            self.last_pos = self.pos
            last = self.next
            self.next = self._next_class()
            if self.cur == _BK or (self.cur == _CR and self.next != _LF):
                self.cur = _map_first(_map_class(self.next))
                return _Break(self.last_pos, True)
            should = self._simple()
            if should is None:
                should = self._pair(last)  # type: ignore[arg-type]
            self.lb8a = self.next == _ZWJ
            if should:
                return _Break(self.last_pos)
        if self.last_pos < len(self.s):
            self.last_pos = len(self.s)
            return _Break(len(self.s))
        return None


# ── fonts ─────────────────────────────────────────────────────────────────────────────


class Font:
    def __init__(self, name: str, fid: str) -> None:
        d = FONTS[name]
        self.name = name
        self.id = fid
        self.ascender = d["ascender"]
        self.descender = d["descender"]
        self.line_gap = d["lineGap"]
        self._widths: dict[str, int] = d["widths"]
        self._codes: dict[str, str] = d["codes"]
        self._kerns: dict[str, int] = d["kerns"]

    def _width(self, ch: str) -> float:
        return self._widths.get(ch, 0)

    def advances(self, s: str) -> list[float]:
        return [self._width(c) + self._kerns.get(c + s[i + 1], 0) if i + 1 < len(s) else self._width(c)
                for i, c in enumerate(s)]  # fmt: skip

    def width_of(self, s: str, size: float) -> float:
        return sum(self.advances(s)) * (size / 1000)

    def encode(self, s: str) -> tuple[list[str], list[tuple[float, float]]]:
        """Hex codes, and each glyph's advance with kerning and without."""
        adv = self.advances(s)
        return [self._codes.get(c, format(ord(c), "x")) for c in s], [
            (a, self._width(c)) for a, c in zip(adv, s, strict=True)
        ]

    def line_height(self, size: float, include_gap: bool = False) -> float:
        gap = self.line_gap if include_gap else 0
        return (self.ascender + gap - self.descender) / 1000 * size


# ── the document ─────────────────────────────────────────────────────────────────────


class Page:
    def __init__(self, width: float, height: float, margin: float) -> None:
        self.width = width
        self.height = height
        self.margins = {"top": margin, "left": margin, "bottom": margin, "right": margin}
        self.content: list[str] = []
        self.fonts: dict[str, Font] = {}

    def max_y(self) -> float:
        return self.height - self.margins["bottom"]


class Document:
    """pdfkit's PDFDocument, as far as the report uses it."""

    def __init__(self, width: float, height: float, margin: float, info: dict[str, str]) -> None:
        self.page_size = (width, height, margin)
        self.info = info
        self.pages: list[Page] = []
        self._fonts: dict[str, Font] = {}
        self.font_size = 12.0
        self.font_obj: Font = self._font("Helvetica")
        self.fill_colour: str | None = None
        self.x = 0.0
        self.y = 0.0
        self._wrapper: Any = None
        self.add_page()

    # pages
    @property
    def page(self) -> Page:
        return self._page

    def add_page(self) -> "Document":
        self._page = Page(*self.page_size)
        self.pages.append(self._page)
        self.x = self._page.margins["left"]
        self.y = self._page.margins["top"]
        self.transform(1, 0, 0, -1, 0, self._page.height)
        return self

    def continue_on_new_page(self) -> None:
        self.add_page()

    def switch_to_page(self, n: int) -> None:
        self._page = self.pages[n]

    def add(self, op: str) -> "Document":
        self._page.content.append(op)
        return self

    # fonts
    def _font(self, name: str) -> Font:
        if name not in self._fonts:
            self._fonts[name] = Font(name, f"F{len(self._fonts) + 1}")
        return self._fonts[name]

    def font(self, name: str) -> "Document":
        self.font_obj = self._font(name)
        return self

    def size(self, size: float) -> "Document":
        self.font_size = size
        return self

    def current_line_height(self, include_gap: bool = False) -> float:
        return self.font_obj.line_height(self.font_size, include_gap)

    def width_of_string(self, s: str, character_spacing: float = 0) -> float:
        return self.font_obj.width_of(s, self.font_size) + character_spacing * (len(s) - 1)

    def move_down(self, lines: float = 1) -> "Document":
        self.y += self.current_line_height(True) * lines
        return self

    # colour
    def _set_colour(self, colour: str, stroke: bool) -> None:
        h = int(colour[1:], 16)
        parts = [h >> 16, h >> 8 & 0xFF, h & 0xFF]
        self.add(f"/DeviceRGB {'CS' if stroke else 'cs'}")
        self.add(f"{' '.join(num_str(p / 255) for p in parts)} {'SCN' if stroke else 'scn'}")

    def fill_color(self, colour: str) -> "Document":
        self._set_colour(colour, False)
        self.fill_colour = colour
        return self

    def stroke_color(self, colour: str) -> "Document":
        self._set_colour(colour, True)
        return self

    # drawing
    def transform(self, a: float, b: float, c: float, d: float, e: float, f: float) -> "Document":
        if (a, b, c, d, e, f) == (1, 0, 0, 1, 0, 0):
            return self
        return self.add(f"{' '.join(number(v) for v in (a, b, c, d, e, f))} cm")

    def rotate(self, angle: float, origin: tuple[float, float]) -> "Document":
        rad = angle * math.pi / 180
        cos, sin = math.cos(rad), math.sin(rad)
        x, y = origin
        x1, y1 = x * cos - y * sin, x * sin + y * cos
        return self.transform(cos, sin, -sin, cos, x - x1, y - y1)

    def save(self) -> "Document":
        return self.add("q")

    def restore(self) -> "Document":
        return self.add("Q")

    def line_width(self, w: float) -> "Document":
        return self.add(f"{number(w)} w")

    def move_to(self, x: float, y: float) -> "Document":
        return self.add(f"{number(x)} {number(y)} m")

    def line_to(self, x: float, y: float) -> "Document":
        return self.add(f"{number(x)} {number(y)} l")

    def bezier(self, *p: float) -> "Document":
        return self.add(f"{' '.join(number(v) for v in p)} c")

    def close_path(self) -> "Document":
        return self.add("h")

    def rect(self, x: float, y: float, w: float, h: float) -> "Document":
        return self.add(f"{number(x)} {number(y)} {number(w)} {number(h)} re")

    def rounded_rect(self, x: float, y: float, w: float, h: float, r: float) -> "Document":
        r = max(0, min(r, min(0.5 * w, 0.5 * h)))
        c = r * (1.0 - KAPPA)
        self.move_to(x + r, y)
        self.line_to(x + w - r, y)
        if r > 0:
            self.bezier(x + w - c, y, x + w, y + c, x + w, y + r)
        self.line_to(x + w, y + h - r)
        if r > 0:
            self.bezier(x + w, y + h - c, x + w - c, y + h, x + w - r, y + h)
        self.line_to(x + r, y + h)
        if r > 0:
            self.bezier(x + c, y + h, x, y + h - c, x, y + h - r)
        self.line_to(x, y + r)
        if r > 0:
            self.bezier(x, y + c, x + c, y, x + r, y)
        return self.close_path()

    def circle(self, x: float, y: float, r: float) -> "Document":
        x -= r
        y -= r
        o = r * KAPPA
        xe, ye, xm, ym = x + r * 2, y + r * 2, x + r, y + r
        self.move_to(x, ym)
        self.bezier(x, ym - o, xm - o, y, xm, y)
        self.bezier(xm + o, y, xe, ym - o, xe, ym)
        self.bezier(xe, ym + o, xm + o, ye, xm, ye)
        self.bezier(xm - o, ye, x, ym + o, x, ym)
        return self.close_path()

    def path(self, d: str) -> "Document":
        _svg_path(self, d)
        return self

    def fill(self, colour: str | None = None) -> "Document":
        if colour:
            self.fill_color(colour)
        return self.add("f")

    def stroke(self) -> "Document":
        return self.add("S")

    def fill_and_stroke(self, fill: str, stroke: str) -> "Document":
        self.fill_color(fill)
        self.stroke_color(stroke)
        return self.add("B")

    # text
    def text(self, s: str, x: float | None = None, y: float | None = None, **options: Any) -> "Document":
        if x is not None:
            self.x = x
        if y is not None:
            self.y = y
        if options.get("lineBreak") is not False and options.get("width") is None:
            options["width"] = self._page.width - self.x - self._page.margins["right"]
        if options.get("width") is not None:
            options["width"] = max(options["width"], 0)
        if options.get("width"):
            wrapper = LineWrapper(self, options)
            wrapper.wrap(s, options)
        else:
            for line in s.split("\n"):
                self._fragment(line, self.x, self.y, options)
                self.x += self.width_of_string(line, options.get("characterSpacing", 0))
        return self

    def _line(self, s: str, options: dict[str, Any]) -> None:
        self._fragment(s, self.x, self.y, options)
        self.y += self.current_line_height(True) + (options.get("lineGap") or 0)

    def _fragment(self, s: str, x: float, y: float, options: dict[str, Any]) -> None:
        s = s.replace("\n", "")
        if not s:
            return
        align = options.get("align") or "left"
        spacing = options.get("characterSpacing") or 0
        if options.get("width"):
            if align == "right":
                x += options["lineWidth"] - self.width_of_string(re.sub(r"\s+$", "", s), spacing)
            elif align == "center":
                x += options["lineWidth"] / 2 - options["textWidth"] / 2
        dy = self.font_obj.ascender / 1000 * self.font_size
        self.save()
        self.transform(1, 0, 0, -1, 0, self._page.height)
        y = self._page.height - y - dy
        self._page.fonts.setdefault(self.font_obj.id, self.font_obj)
        self.add("BT")
        self.add(f"1 0 0 1 {number(x)} {number(y)} Tm")
        self.add(f"/{self.font_obj.id} {number(self.font_size)} Tf")
        if spacing:
            self.add(f"{number(spacing)} Tc")
        encoded, positions = self.font_obj.encode(s)
        commands: list[str] = []
        last = 0

        def segment(cur: int) -> None:
            nonlocal last
            if last < cur:
                advance = positions[cur - 1][0] - positions[cur - 1][1]
                commands.append(f"<{''.join(encoded[last:cur])}> {number(-advance)}")
            last = cur

        for i, (x_advance, width) in enumerate(positions):
            if x_advance - width != 0:
                segment(i + 1)
        segment(len(positions))
        if commands:
            self.add(f"[{' '.join(commands)}] TJ")
        self.add("ET")
        self.restore()

    # the file
    def output(self) -> bytes:
        objects: list[bytes] = []

        def ref(body: bytes) -> int:
            objects.append(body)
            return len(objects)

        def stream(data: bytes) -> bytes:
            packed = zlib.compress(data)
            return b"<<\n/Length %d\n/Filter /FlateDecode\n>>\nstream\n" % len(packed) + packed + b"\nendstream"

        font_refs = {
            f.id: ref(f"<<\n/Type /Font\n/BaseFont /{f.name}\n/Subtype /Type1\n/Encoding /WinAnsiEncoding\n>>".encode())
            for f in self._fonts.values()
        }
        pages_id = len(objects) + 1 + len(self.pages) * 2
        kids = []
        for p in self.pages:
            # Every operator ends with a newline, as pdfkit writes them.
            content = ref(stream("".join(f"{op}\n" for op in p.content).encode("latin-1")))
            fonts = "".join(f"/{fid} {font_refs[fid]} 0 R\n" for fid in sorted(p.fonts, key=lambda k: int(k[1:])))
            kids.append(
                ref(
                    (
                        f"<<\n/Type /Page\n/Parent {pages_id} 0 R\n"
                        f"/MediaBox [0 0 {num_str(p.width)} {num_str(p.height)}]\n"
                        f"/Contents {content} 0 R\n/Resources <<\n/ProcSet [/PDF /Text /ImageB /ImageC /ImageI]\n"
                        f"/Font <<\n{fonts}>>\n>>\n>>"
                    ).encode()
                )
            )
        assert (
            ref(f"<<\n/Type /Pages\n/Count {len(kids)}\n/Kids [{' '.join(f'{k} 0 R' for k in kids)}]\n>>".encode())
            == pages_id
        )
        catalog = ref(f"<<\n/Type /Catalog\n/Pages {pages_id} 0 R\n>>".encode())
        info = ref(
            ("<<\n" + "".join(f"/{k} {_pdf_string(v)}\n" for k, v in self.info.items()) + ">>").encode("latin-1")
        )
        out = bytearray(b"%PDF-1.3\n%\xff\xff\xff\xff\n")
        offsets = []
        for i, body in enumerate(objects, 1):
            offsets.append(len(out))
            out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
        xref = len(out)
        out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
        for o in offsets:
            out += b"%010d 00000 n \n" % o
        out += b"trailer\n<<\n/Size %d\n/Root %d 0 R\n/Info %d 0 R\n>>\nstartxref\n%d\n%%%%EOF\n" % (
            len(objects) + 1, catalog, info, xref,
        )  # fmt: skip
        return bytes(out)


def _pdf_string(s: str) -> str:
    """A PDF text string: UTF-16 with a byte-order mark when it is not plain ASCII."""
    if all(32 <= ord(c) < 127 for c in s):
        return "(" + s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ")"
    return "<feff" + s.encode("utf-16-be", "surrogatepass").hex() + ">"


# ── wrapping (pdfkit's LineWrapper, without columns, indents or justification) ─────────


class LineWrapper:
    def __init__(self, doc: Document, options: dict[str, Any]) -> None:
        self.doc = doc
        self.character_spacing = options.get("characterSpacing") or 0
        self.line_width = options["width"]
        self.space_left = self.line_width
        self.start_x = doc.x
        self.start_y = doc.y
        self.ellipsis = options.get("ellipsis")
        self.height = options.get("height")
        self.max_y = pdf_number(self.start_y + self.height) if self.height is not None else pdf_number(doc.page.max_y())
        self.last_line = False

    def word_width(self, word: str) -> float:
        return pdf_number(self.doc.width_of_string(word, self.character_spacing) + self.character_spacing)

    def can_fit(self, word: str, w: float) -> bool:
        if word[-1:] != SOFT_HYPHEN:
            return w <= self.space_left
        return w + self.word_width(HYPHEN) <= self.space_left

    def each_word(self, text: str, fn: Callable[[str, float, _Break, _Break | None], Any]) -> None:
        breaker = LineBreaker(text)
        last: _Break | None = None
        widths: dict[str, float] = {}
        while (bk := breaker.next_break()) is not None:
            word = text[(last.position if last else 0) : bk.position]
            w = widths[word] if word in widths else widths.setdefault(word, self.word_width(word))
            if w > self.line_width:
                lbk = last
                fbk = _Break(0)
                go_on = True
                while word:
                    if w > self.space_left:
                        n = math.ceil(self.space_left / (w / len(word)))
                        w = self.word_width(word[:n])
                        might_grow = w <= self.space_left and n < len(word)
                    else:
                        n = len(word)
                        might_grow = False
                    must_shrink = w > self.space_left and n > 0
                    while must_shrink or might_grow:
                        if must_shrink:
                            n -= 1
                            w = self.word_width(word[:n])
                            must_shrink = w > self.space_left and n > 0
                        else:
                            n += 1
                            w = self.word_width(word[:n])
                            must_shrink = w > self.space_left and n > 0
                            might_grow = w <= self.space_left and n < len(word)
                    if n == 0 and self.space_left == self.line_width:
                        n = 1
                    fbk.required = bk.required or n < len(word)
                    go_on = fn(word[:n], w, fbk, lbk)
                    lbk = _Break(0, False)
                    word = word[n:]
                    w = self.word_width(word)
                    if go_on is False:
                        break
            else:
                go_on = fn(word, w, bk, last)
            if go_on is False:
                break
            last = bk

    def wrap(self, text: str, options: dict[str, Any]) -> None:
        doc = self.doc
        next_y = doc.y + doc.current_line_height(True)
        if doc.y > self.max_y or next_y > self.max_y:
            self.next_section()
        state: dict[str, Any] = {"buffer": "", "width": 0.0, "wc": 0}

        def emit_line() -> None:
            options["textWidth"] = state["width"]
            options["wordCount"] = state["wc"]
            options["lineWidth"] = self.line_width
            doc._line(state["buffer"], options)

        def on_word(word: str, w: float, bk: _Break, last: _Break | None) -> Any:
            if last is None or last.required:
                self.space_left = self.line_width
            if self.can_fit(word, w):
                state["buffer"] += word
                state["width"] += w
                state["wc"] += 1
            if bk.required or not self.can_fit(word, w):
                lh = doc.current_line_height(True)
                if self.height is not None and self.ellipsis and pdf_number(doc.y + lh * 2) > self.max_y:
                    if self.ellipsis is True:
                        self.ellipsis = "…"
                    buf = re.sub(r"\s+$", "", state["buffer"])
                    tw = self.word_width(buf + self.ellipsis)
                    while buf and tw > self.line_width:
                        buf = re.sub(r"\s+$", "", buf[:-1])
                        tw = self.word_width(buf + self.ellipsis)
                    if tw <= self.line_width:
                        buf = buf + self.ellipsis
                    state["buffer"] = buf
                    state["width"] = self.word_width(buf)
                if bk.required:
                    if w > self.space_left:
                        emit_line()
                        state.update(buffer=word, width=w, wc=1)
                    self.last_line = True
                if state["buffer"][-1:] == SOFT_HYPHEN:
                    state["buffer"] = state["buffer"][:-1] + HYPHEN
                    self.space_left -= self.word_width(HYPHEN)
                emit_line()
                if pdf_number(doc.y + lh) > self.max_y and not self.next_section():
                    state.update(buffer="", wc=0)
                    return False
                if bk.required:
                    self.space_left = self.line_width
                    state.update(buffer="", width=0.0, wc=0)
                    return 0
                self.space_left = self.line_width - w
                state.update(buffer=word, width=w, wc=1)
                return 1
            self.space_left -= w
            return self.space_left

        self.each_word(text, on_word)
        if state["wc"] > 0:
            emit_line()
        doc.x = self.start_x

    def next_section(self) -> bool:
        if self.height is not None:
            return False
        doc = self.doc
        doc.continue_on_new_page()
        self.start_y = doc.page.margins["top"]
        self.max_y = doc.page.max_y()
        doc.x = self.start_x
        if doc.fill_colour:
            doc.fill_color(doc.fill_colour)
        return True


# ── SVG paths (pdfkit's SVGPath, for the moves, lines, arcs and closes the report draws) ─


_PARAMETERS = {"A": 7, "a": 7, "C": 6, "c": 6, "H": 1, "h": 1, "L": 2, "l": 2, "M": 2, "m": 2, "Q": 4, "q": 4,
               "S": 4, "s": 4, "T": 2, "t": 2, "V": 1, "v": 1, "Z": 0, "z": 0}  # fmt: skip


def _read_number(s: str, cursor: int) -> tuple[int, float | None]:
    i, value, state = cursor, "", "none"
    while i < len(s):
        c = s[i]
        if c in "+-" and state in ("none", "e"):
            state = "sign" if state == "none" else "exponent_sign"
            value += c
        elif c.isdigit() and c.isascii():
            state = {"none": "whole", "sign": "whole", "whole": "whole", "decimal_point": "decimal",
                     "decimal": "decimal", "e": "exponent", "exponent_sign": "exponent",
                     "exponent": "exponent"}.get(state, "")  # fmt: skip
            if not state:
                break
            value += c
        elif c == "." and state in ("none", "sign", "whole"):
            state = "decimal_point"
            value += c
        elif c in "eE" and state in ("whole", "decimal_point", "decimal"):
            state = "e"
            value += c
        else:
            break
        i += 1
    m = re.match(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?", value)
    if not m:
        return cursor, None
    return i - 1, float(m.group(0))


def _parse(path: str) -> list[tuple[str, list[float]]]:
    out: list[tuple[str, list[float]]] = []
    command: str | None = None
    args: list[float] = []
    count = 0
    can_comma = had_comma = False
    i = 0
    while i < len(path):
        c = path[i]
        if c in " \t\r\n":
            i += 1
            continue
        if can_comma and c == ",":
            if had_comma:
                break
            had_comma = True
            i += 1
            continue
        if c in _PARAMETERS:
            if had_comma or (command is None and c not in "Mm") or (command is not None and args):
                return out
            command, args, count, can_comma = c, [], _PARAMETERS[c], False
            if count == 0:
                out.append((command, args))
            i += 1
            continue
        if command is None:
            return out
        num: float | None = None
        cursor = i
        if command in "Aa" and len(args) in (3, 4):
            num = 0.0 if c == "0" else 1.0 if c == "1" else None
        elif command in "Aa" and len(args) in (0, 1) and c in "+-":
            num = None
        else:
            cursor, num = _read_number(path, i)
        if num is None:
            return out
        args.append(num)
        can_comma, had_comma = True, False
        i = cursor + 1
        if len(args) == count:
            out.append((command, args))
            command = {"M": "L", "m": "l"}.get(command, command)
            args = []
    return out


def _svg_path(doc: Document, d: str) -> None:
    cx = cy = sx = sy = 0.0
    for command, a in _parse(d):
        if command == "M":
            cx, cy = a[0], a[1]
            sx, sy = cx, cy
            doc.move_to(cx, cy)
        elif command == "L":
            cx, cy = a[0], a[1]
            doc.line_to(cx, cy)
        elif command == "A":
            for seg in _arc_segments(a[5], a[6], a[0], a[1], int(a[3]), int(a[4]), a[2], cx, cy):
                doc.bezier(*_segment_to_bezier(*seg))
            cx, cy = a[5], a[6]
        elif command in "Zz":
            doc.close_path()
            cx, cy = sx, sy


def _arc_segments(x: float, y: float, rx: float, ry: float, large: int, sweep: int, rotate_x: float,
                  ox: float, oy: float) -> list[tuple[float, ...]]:  # fmt: skip
    th = rotate_x * (math.pi / 180)
    sin_th, cos_th = math.sin(th), math.cos(th)
    rx, ry = abs(rx), abs(ry)
    px = cos_th * (ox - x) * 0.5 + sin_th * (oy - y) * 0.5
    py = cos_th * (oy - y) * 0.5 - sin_th * (ox - x) * 0.5
    pl = px * px / (rx * rx) + py * py / (ry * ry)
    if pl > 1:
        pl = math.sqrt(pl)
        rx *= pl
        ry *= pl
    a00, a01, a10, a11 = cos_th / rx, sin_th / rx, -sin_th / ry, cos_th / ry
    x0, y0 = a00 * ox + a01 * oy, a10 * ox + a11 * oy
    x1, y1 = a00 * x + a01 * y, a10 * x + a11 * y
    d = (x1 - x0) * (x1 - x0) + (y1 - y0) * (y1 - y0)
    if d == 0:
        # An arc that ends where it starts (a doughnut with one slice): in JavaScript the
        # centre comes out as NaN and no segment is drawn.
        return []
    sfactor = math.sqrt(max(1 / d - 0.25, 0))
    if sweep == large:
        sfactor = -sfactor
    xc = 0.5 * (x0 + x1) - sfactor * (y1 - y0)
    yc = 0.5 * (y0 + y1) + sfactor * (x1 - x0)
    th0 = math.atan2(y0 - yc, x0 - xc)
    th1 = math.atan2(y1 - yc, x1 - xc)
    th_arc = th1 - th0
    if th_arc < 0 and sweep == 1:
        th_arc += 2 * math.pi
    elif th_arc > 0 and sweep == 0:
        th_arc -= 2 * math.pi
    segments = math.ceil(abs(th_arc / (math.pi * 0.5 + 0.001)))
    return [
        (xc, yc, th0 + i * th_arc / segments, th0 + (i + 1) * th_arc / segments, rx, ry, sin_th, cos_th)
        for i in range(segments)
    ]


def _segment_to_bezier(cx: float, cy: float, th0: float, th1: float, rx: float, ry: float, sin_th: float,
                       cos_th: float) -> list[float]:  # fmt: skip
    a00, a01, a10, a11 = cos_th * rx, -sin_th * ry, sin_th * rx, cos_th * ry
    th_half = 0.5 * (th1 - th0)
    t = 8 / 3 * math.sin(th_half * 0.5) * math.sin(th_half * 0.5) / math.sin(th_half)
    x1 = cx + math.cos(th0) - t * math.sin(th0)
    y1 = cy + math.sin(th0) + t * math.cos(th0)
    x3 = cx + math.cos(th1)
    y3 = cy + math.sin(th1)
    x2 = x3 + t * math.sin(th1)
    y2 = y3 - t * math.cos(th1)
    return [a00 * x1 + a01 * y1, a10 * x1 + a11 * y1, a00 * x2 + a01 * y2, a10 * x2 + a11 * y2,
            a00 * x3 + a01 * y3, a10 * x3 + a11 * y3]  # fmt: skip

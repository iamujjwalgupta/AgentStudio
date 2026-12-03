"""The Excel, PDF and PowerPoint files the Python code makes hold what the Next.js code's
files hold (tests/fixtures/deliverable_files.json, read from them by
tests/fixtures/extract_deliverable_files.py): the same sheets, cells, formats and
styles; the same text in the same places on the same pages; the same slides."""

import json
import math
from pathlib import Path

import pytest

from app.deliverables import files
from app.deliverables.model import normalize
from tests import deliverable_files as read

HERE = Path(__file__).parent / "fixtures"
CASES = json.loads((HERE / "deliverable_vectors.json").read_text(encoding="utf-8"))["cases"]
WANT = json.loads((HERE / "deliverable_files.json").read_text(encoding="utf-8"))


def as_json(v):
    return json.loads(json.dumps(v, ensure_ascii=False))


@pytest.mark.parametrize("name", list(CASES))
def test_excel_matches_nextjs(name):
    got = as_json(read.xlsx(files.to_xlsx(normalize(CASES[name]["raw"]))))
    want = WANT[name]["xlsx"]
    assert [s["title"] for s in got["sheets"]] == [s["title"] for s in want["sheets"]]
    for mine, theirs in zip(got["sheets"], want["sheets"], strict=True):
        for key in ("gridlines", "freeze", "filter", "merged", "widths", "heights"):
            assert mine[key] == theirs[key], f"{mine['title']}: {key}"
        assert set(mine["cells"]) == set(theirs["cells"]), mine["title"]
        for coord, cell in theirs["cells"].items():
            assert same_cell(mine["cells"][coord], cell), f"{mine['title']}!{coord}: {mine['cells'][coord]} != {cell}"


def same_cell(a: list, b: list) -> bool:
    """Equal, numbers to within the 16th significant digit (openpyxl writes 16, exceljs 17)."""
    # An empty string and an empty cell look the same; openpyxl saves the first as the second.
    va, vb = (None if a[0] == "" else a[0]), (None if b[0] == "" else b[0])
    if va is None and vb is None:
        return a[1:] == b[1:]
    if isinstance(va, (int, float)) and isinstance(vb, (int, float)) and not isinstance(va, bool):
        if not math.isclose(va, vb, rel_tol=1e-15, abs_tol=1e-300):
            return False
        return a[1:] == b[1:]
    return a == b


@pytest.mark.parametrize("name", list(CASES))
def test_pdf_matches_nextjs(name):
    got = as_json(read.pdf(files.to_pdf(normalize(CASES[name]["raw"]))))
    want = WANT[name]["pdf"]
    assert len(got["pages"]) == len(want["pages"])
    for i, (mine, theirs) in enumerate(zip(got["pages"], want["pages"], strict=True), 1):
        assert mine == theirs, f"page {i}"


PALETTE = {"00338D", "0091DA", "00A3A1", "483698", "C6007E", "F68D2E"}


def _random_slices(deck: dict) -> dict:
    """pptxgenjs gives a doughnut's slices after the sixth a random palette colour; the
    Python code repeats the palette. Any palette colour counts as the same there."""
    for s in deck["slides"]:
        for sh in s["shapes"]:
            chart = sh.get("chart")
            if chart and chart["types"] == ["doughnutChart"]:
                for ser in chart["series"]:
                    ser["points"] = [[i, "palette" if int(i) >= 6 and c in PALETTE else c] for i, c in ser["points"]]
    return deck


@pytest.mark.parametrize("name", list(CASES))
def test_powerpoint_matches_nextjs(name):
    got = _random_slices(as_json(read.pptx(files.to_pptx(normalize(CASES[name]["raw"])))))
    want = _random_slices(WANT[name]["pptx"])
    assert got["size"] == want["size"]
    assert len(got["slides"]) == len(want["slides"])
    for i, (mine, theirs) in enumerate(zip(got["slides"], want["slides"], strict=True), 1):
        assert mine["background"] == theirs["background"], f"slide {i}"
        assert mine["layout"] == theirs["layout"], f"slide {i}: layout"
        assert len(mine["shapes"]) == len(theirs["shapes"]), f"slide {i}"
        for j, (a, b) in enumerate(zip(mine["shapes"], theirs["shapes"], strict=True)):
            assert a == b, f"slide {i}, shape {j}"

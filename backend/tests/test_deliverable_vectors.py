"""A result's model and formatting do exactly what the Next.js code does
(src/lib/deliverable.ts), on answers recorded from it by
tests/fixtures/make_deliverable_vectors.mjs: values written as Intl writes them,
compact chart labels, guessed column formats, names, and tidying odd input."""

import json
from pathlib import Path
from typing import Any

import pytest

from app.deliverables.model import file_base, format_compact, format_value, guess_format, humanize, normalize
from app.export.js import UNDEFINED

V = json.loads((Path(__file__).parent / "fixtures" / "deliverable_vectors.json").read_text(encoding="utf-8"))


def undef(v: Any) -> Any:
    return UNDEFINED if v == "<undefined>" else v


def as_json(v: Any) -> Any:
    return json.loads(json.dumps(v))


@pytest.mark.parametrize("c", ["INR", "USD", "EUR", "GBP", "JPY", "AED", "SGD", "CHF", "XYZ"])
def test_values_read_as_in_nextjs(c):
    bad = [
        (v["v"], v["f"], v["out"], got)
        for v in V["formatted"]
        if v["c"] == c and (got := format_value(undef(v["v"]), v["f"], c)) != v["out"]
    ]
    assert bad == []


def test_compact_labels_match_nextjs():
    bad = []
    for v in V["compact"]:
        n = float(v["v"]) if isinstance(v["v"], str) else v["v"]
        got = format_compact(n, v["f"], v["c"])
        if got != v["out"]:
            bad.append((v["v"], v["f"], v["c"], v["out"], got))
    assert bad == []


def test_guessed_formats_names_and_file_names_match_nextjs():
    assert [guess_format(g["key"], [undef(x) for x in g["values"]]) for g in V["guesses"]] == [
        g["out"] for g in V["guesses"]
    ]
    assert [humanize(h["key"]) for h in V["humanized"]] == [h["out"] for h in V["humanized"]]
    assert [file_base({"title": f["title"]}) for f in V["files"]] == [f["out"] for f in V["files"]]


@pytest.mark.parametrize("v", V["normalized"], ids=lambda v: str(v["raw"])[:30])
def test_tidying_matches_nextjs(v):
    got = as_json(normalize(undef(v["raw"])))
    want = v["out"]
    if not isinstance(v["raw"], dict) or "generatedAt" not in v["raw"]:
        got.pop("generatedAt"), want.pop("generatedAt")  # the time of the call
    assert got == want


@pytest.mark.parametrize("name", list(V["cases"]))
def test_sample_results_tidy_as_in_nextjs(name):
    case = V["cases"][name]
    d = normalize(case["raw"])
    assert as_json(d) == case["normalized"]
    assert file_base(d) == case["fileBase"]

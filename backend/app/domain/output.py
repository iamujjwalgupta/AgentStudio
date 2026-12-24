"""What an agent's runs must hand back: its output as a contract.

spec.output.type names the main deliverable, spec.output.also the extra files, and
spec.output.required (default true) whether a run that does not produce them is
marked "needs review" rather than succeeded. Office files (Word, PDF, Excel,
PowerPoint) are built by the platform from the run's checked result, never typed by
the model. spec.output.format stays as the text older readers show.

An agent saved before types existed has only the free-text format: `contract_of`
reads a type from it ("Markdown report and checked CSV" is a Markdown report plus a
checked copy), marked `inferred` so the builder can show how it was read.
"""

import re
from dataclasses import dataclass, field
from typing import Any

from app.export.js import text
from app.export.prompt import normalise_inputs

TYPES = ("answer", "docx", "pdf", "xlsx", "pptx", "dashboard", "csv", "md", "json")
OFFICE = ("docx", "pdf", "xlsx", "pptx")
ALSO = ("checked_copy", "xlsx_tables")

LABEL = {
    "answer": "Short answer",
    "docx": "Word report",
    "pdf": "PDF report",
    "xlsx": "Excel workbook",
    "pptx": "PowerPoint",
    "dashboard": "Dashboard",
    "csv": "CSV table",
    "md": "Markdown report",
    "json": "JSON data",
}
ALSO_LABEL = {
    "checked_copy": "a checked copy of the uploaded file (CSV)",
    "xlsx_tables": "an Excel workbook of the result's tables",
}


@dataclass(frozen=True)
class Contract:
    type: str
    also: tuple[str, ...] = field(default_factory=tuple)
    required: bool = True
    inferred: bool = False

    @property
    def label(self) -> str:
        return LABEL[self.type]

    def as_json(self) -> dict[str, Any]:
        return {"type": self.type, "also": list(self.also), "required": self.required, "inferred": self.inferred}


def _infer(fmt: str, takes_file: bool, writes: bool) -> tuple[str, tuple[str, ...]]:
    """`writes`: the agent has write_file. Without it a "Markdown" or "table" format
    describes how the answer reads, not a file it must write."""
    f = fmt.lower()
    if "dashboard" in f:
        kind = "dashboard"
    elif re.search(r"\bword\b|docx", f):
        kind = "docx"
    elif re.search(r"\bpdf\b", f):
        kind = "pdf"
    elif re.search(r"power ?point|pptx|slides?|deck", f):
        kind = "pptx"
    elif re.search(r"markdown|\bmd\b|report|findings sheet|memo", f):
        kind = "md"
    elif re.search(r"\bexcel\b|xlsx|workbook", f) and "csv" not in f:
        kind = "xlsx"
    elif re.search(r"\bcsv\b|table", f):
        kind = "csv"
    else:
        kind = "answer"
    if kind in ("md", "csv") and not writes:
        kind = "answer"
    also: tuple[str, ...] = ()
    copy = re.search(r"(checked|corrected|clean(ed)?)\s+(copy|csv|file)|\bcsv\b", f)
    if writes and takes_file and kind != "csv" and copy:
        also = ("checked_copy",)
    return kind, also


def contract_of(spec: dict[str, Any]) -> Contract:
    raw = spec.get("output")
    output: dict[str, Any] = raw if isinstance(raw, dict) else {}
    kind = output.get("type")
    if kind in TYPES:
        also = tuple(a for a in output.get("also") or [] if a in ALSO)
        return Contract(kind, also, output.get("required") is not False)
    takes_file = any(i["type"] == "file" for i in normalise_inputs(spec.get("inputs")))
    writes = any(isinstance(t, dict) and t.get("id") == "write_file" for t in spec.get("tools") or [])
    kind, also = _infer(text(output.get("format") or ""), takes_file, writes)
    return Contract(kind, also, True, inferred=True)


def instruction(c: Contract) -> str:
    """What the agent is told it must hand back."""
    main = {
        "answer": "a short answer: your final message, with present_result for any figures or tables",
        "dashboard": "a dashboard: call present_result with the figures, charts and tables",
        "csv": "a CSV file you write with write_file (from a query, never retyped)",
        "md": "a Markdown report you write with write_file as a .md file",
        "json": "a JSON file you write with write_file as a .json file, valid JSON and nothing else in it",
    }.get(
        c.type,
        f"a {c.label}, which the platform builds from your result: call present_result with a one-sentence "
        "summary, the figures and the tables, and give the narrative in your final message. Never write the "
        f".{c.type} file yourself",
    )
    also = [
        "a checked copy of the uploaded file (write_file with source_document and drop_rows_sql)"
        if a == "checked_copy"
        else "an Excel workbook of your result's tables, which the platform builds from present_result"
        for a in c.also
    ]
    required = " These are required: a run that ends without them is marked for review." if c.required else ""
    return f"\nDELIVERABLE CONTRACT\nHand back {main}.{f' Also: {"; ".join(also)}.' if also else ''}{required}"


def missing_parts(
    c: Contract, steps: list[dict[str, Any]], answer: str, *, built: list[str] | None = None
) -> list[str]:
    """What the contract asks for that the run has not produced, from its steps.

    Before the run ends (`built` None) an office deliverable needs the result it will
    be built from (present_result); after, the built file itself (`built`: names of the
    files the platform made)."""
    ok = [s for s in steps if s.get("kind") == "tool" and (s.get("status") or "") != "error"]
    files = [s["output"] for s in ok if s.get("tool") == "write_file" and isinstance(s.get("output"), dict)]
    names = [text(f.get("file") or "").lower() for f in files]
    presented = any(s.get("tool") == "present_result" for s in ok)
    missing: list[str] = []
    if c.type == "md" and not any(n.endswith(".md") for n in names):
        missing.append("the Markdown report (.md, with write_file)")
    elif c.type == "csv" and not any(n.endswith(".csv") for n in names):
        missing.append("the CSV file (with write_file)")
    elif c.type == "json" and not any(n.endswith(".json") for n in names):
        missing.append("the JSON file (.json, with write_file)")
    elif c.type == "dashboard" and not presented:
        missing.append("the dashboard (present_result)")
    elif c.type == "answer" and not answer.strip():
        missing.append("a final answer")
    elif c.type in OFFICE:
        if built is None and not presented:
            missing.append(f"the result the {c.label} is built from (present_result)")
        elif built is not None and not any(b.lower().endswith(f".{c.type}") for b in built):
            missing.append(f"the {c.label}")
    if "checked_copy" in c.also and not any(f.get("copiedFrom") for f in files):
        missing.append("the checked copy of the uploaded file (write_file with source_document)")
    if "xlsx_tables" in c.also:
        if built is None and not presented:
            missing.append("the result the Excel workbook is built from (present_result)")
        elif built is not None and not any(b.lower().endswith(".xlsx") for b in built):
            missing.append("the Excel workbook of the result's tables")
    return missing


__all__ = [
    "ALSO",
    "ALSO_LABEL",
    "LABEL",
    "OFFICE",
    "TYPES",
    "Contract",
    "contract_of",
    "instruction",
    "missing_parts",
]

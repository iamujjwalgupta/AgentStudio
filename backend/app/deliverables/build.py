"""Office files a run hands back, built by the platform from the run's checked result.

When an agent's output contract (app/domain/output.py) names a Word, PDF, Excel or
PowerPoint deliverable, or an Excel workbook of the result's tables, the file is made
here when the run completes, from what the run recorded: its result (present_result:
summary, figures, tables, findings, next actions, every figure from a query) and its
final answer as the narrative. The model never writes office files; their figures
are the ones the result already checked. Each file is stored as a generated document
of the run, so it is shown first as its deliverable.
"""

import asyncio
import io
import re
import time
from datetime import datetime
from typing import Any

import docx
from docx.shared import Pt, RGBColor

from app.deliverables.files import to_pdf, to_pptx, to_xlsx
from app.deliverables.model import format_value, normalize
from app.domain.output import OFFICE, contract_of
from app.domain.timezones import zone
from app.export.js import text

NAVY = RGBColor(0x00, 0x33, 0x8D)
TABLE_CAP = 500


def _plain(s: str) -> str:
    return re.sub(r"[*_`]+", "", s)


def to_docx(d: dict[str, Any], answer: str, agent: str, tz: str = "UTC") -> bytes:
    """A Word report: title, summary, key figures, the agent's narrative, each table,
    findings and next actions."""
    doc = docx.Document()
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(10.5)
    title = doc.add_heading(text(d.get("title") or agent), level=0)
    for r in title.runs:
        r.font.color.rgb = NAVY
    sub = " · ".join(x for x in [text(d.get("subtitle") or ""), agent, _when(d.get("generatedAt"), tz)] if x)
    if sub:
        doc.add_paragraph(sub).runs[0].italic = True
    if d.get("summary"):
        p = doc.add_paragraph()
        p.add_run(text(d["summary"])).bold = True

    kpis = d.get("kpis") or []
    if kpis:
        doc.add_heading("Key figures", level=1)
        t = doc.add_table(rows=0, cols=3)
        t.style = "Light List Accent 1"
        for k in kpis:
            cells = t.add_row().cells
            cells[0].text = text(k.get("label"))
            cells[1].text = format_value(k.get("value"), k.get("format"), d.get("currency") or "INR")
            cells[2].text = text(k.get("note") or "")

    if answer.strip():
        doc.add_heading("Summary", level=1)
        for line in answer.splitlines():
            s = line.strip()
            if not s or set(s) <= {"-", "*", "_"}:
                continue
            if s.startswith("#"):
                doc.add_heading(_plain(s.lstrip("#").strip()), level=2)
            elif re.match(r"^([-*•]|\d+[.)])\s+", s):
                doc.add_paragraph(_plain(re.sub(r"^([-*•]|\d+[.)])\s+", "", s)), style="List Bullet")
            else:
                doc.add_paragraph(_plain(s))

    for tbl in d.get("tables") or []:
        cols = tbl.get("columns") or []
        rows = (tbl.get("rows") or [])[:TABLE_CAP]
        if not cols:
            continue
        doc.add_heading(text(tbl.get("title") or "Table"), level=1)
        t = doc.add_table(rows=1, cols=len(cols))
        t.style = "Light Grid Accent 1"
        for i, c in enumerate(cols):
            t.rows[0].cells[i].text = text(c.get("label") or c.get("key"))
        for row in rows:
            cells = t.add_row().cells
            for i, c in enumerate(cols):
                cells[i].text = format_value(row.get(c.get("key")), c.get("format"), d.get("currency") or "INR")
        if tbl.get("truncated"):
            doc.add_paragraph(f"First {len(rows)} of {tbl['truncated']} rows.").runs[0].italic = True

    findings = d.get("findings") or []
    if findings:
        doc.add_heading("Findings", level=1)
        for f in findings:
            p = doc.add_paragraph(style="List Bullet")
            p.add_run(text(f.get("title"))).bold = True
            if f.get("detail"):
                p.add_run(f" — {text(f['detail'])}")
    actions = d.get("actions") or []
    if actions:
        doc.add_heading("Next actions", level=1)
        for a in actions:
            doc.add_paragraph(
                f"{text(a.get('text'))}{f' ({text(a.get("owner"))})' if a.get('owner') else ''}", style="List Bullet"
            )
    if d.get("sources"):
        doc.add_paragraph(f"Sources: {', '.join(text(s) for s in d['sources'])}").runs[0].italic = True

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def _when(iso: Any, tz: str) -> str:
    try:
        at = datetime.fromisoformat(text(iso).replace("Z", "+00:00"))
        return (at if at.tzinfo is None else at.astimezone(zone(tz))).strftime("%d %b %Y")
    except (ValueError, OverflowError):
        return ""


def _file_name(agent: str, ext: str, now: datetime) -> str:
    base = re.sub(r"[^\w.\- ]+", " ", agent).strip() or "Result"
    return f"{re.sub(r' +', ' ', base)} - {now.strftime('%d %b %Y')}.{ext}"


def _bytes(kind: str, d: dict[str, Any], answer: str, agent: str, tz: str) -> bytes:
    if kind == "docx":
        return to_docx(d, answer, agent, tz)
    if kind == "pdf":
        return to_pdf(d, tz)
    if kind == "pptx":
        return to_pptx(d, tz)
    return to_xlsx(d, tz)


async def build_run_files(deps: Any, run_id: str, spec: dict[str, Any]) -> list[str]:
    """Builds the office files the agent's contract names, from the run's record. Returns
    the names of the files made."""
    contract = contract_of(spec)
    kinds = [contract.type] if contract.type in OFFICE else []
    if "xlsx_tables" in contract.also and "xlsx" not in kinds:
        kinds.append("xlsx")
    if not kinds:
        return []
    run = await deps.one(
        """select r.org_id::text as org_id, r.output, r.started_by::text as started_by, a.name as agent, o.timezone
             from runs r join agents a on a.id = r.agent_id join orgs o on o.id = r.org_id
            where r.id = cast(:r as uuid)""",
        r=run_id,
    )
    if not run:
        return []
    row = await deps.one(
        "select spec from deliverables where run_id = cast(:r as uuid) order by created_at desc limit 1", r=run_id
    )
    agent = text(run["agent"] or spec.get("name") or "Result")
    answer = text(run["output"] or "")
    d = normalize(row["spec"]) if row else normalize({"title": agent, "summary": answer[:1500]})
    # Dated by the workspace's clock, as every time in the app is.
    tz = run["timezone"] or "UTC"
    now = datetime.now(zone(tz))
    made = []
    folder = deps.storage_root / "artifacts" / run["org_id"]
    for kind in kinds:
        body = await asyncio.to_thread(_bytes, kind, d, answer, agent, tz)
        name = _file_name(agent, kind, now)
        target = folder / f"{int(time.time() * 1000)}-{name}"

        def save(target: Any = target, body: bytes = body) -> int:
            folder.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)
            return len(body)

        size = await asyncio.to_thread(save)
        await deps.q(
            """insert into documents (org_id, name, mime, path, size_bytes, uploaded_by, run_id)
               values (cast(:o as uuid), :n, 'generated', :p, :s, cast(:u as uuid), cast(:r as uuid))""",
            o=run["org_id"],
            n=name,
            p=str(target),
            s=size,
            u=run["started_by"],
            r=run_id,
        )
        made.append(name)
    return made


__all__ = ["build_run_files", "to_docx"]

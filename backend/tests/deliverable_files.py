"""What is in an Excel workbook, PDF report or PowerPoint deck made from a result, as plain
data, so a file the Python code makes can be compared with one the Next.js code made
(different libraries never write the same bytes). Used by
tests/fixtures/extract_deliverable_files.py on the Next.js files and by
tests/test_deliverable_files.py on the Python ones."""

import io
from datetime import datetime
from typing import Any

import openpyxl


def _colour(c: Any) -> Any:
    if c is None:
        return None
    rgb = getattr(c, "rgb", None)
    if isinstance(rgb, str):
        return rgb
    theme = getattr(c, "theme", None)
    return f"theme:{theme}" if theme is not None else None


def _value(v: Any) -> Any:
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def _side(side: Any) -> list[Any]:
    return [side.style, _colour(side.color)] if side is not None else [None, None]


def _widths(ws: Any) -> dict[str, float]:
    """Column widths, one per column (a file may give one width to a range of them)."""
    from openpyxl.utils import get_column_letter

    out: dict[str, float] = {}
    for dim in ws.column_dimensions.values():
        if dim.width and dim.min:
            for i in range(dim.min, (dim.max or dim.min) + 1):
                out[get_column_letter(i)] = dim.width
    return dict(sorted(out.items()))


def xlsx(data: bytes) -> dict[str, Any]:
    wb = openpyxl.load_workbook(io.BytesIO(data))
    sheets = []
    for ws in wb.worksheets:
        cells = {}
        for row in ws.iter_rows():
            for c in row:
                if (c.value is None or c.value == "") and not c.has_style:
                    continue
                f, a = c.font, c.alignment
                cells[c.coordinate] = [
                    _value(c.value),
                    c.number_format,
                    bool(f.b),
                    bool(f.i),
                    f.sz,
                    _colour(f.color),
                    _colour(c.fill.fgColor) if c.fill.fill_type else None,
                    a.horizontal,
                    a.vertical,
                    bool(a.wrap_text),
                    a.indent or 0,
                    _side(c.border.top),
                    _side(c.border.bottom),
                ]
        sheets.append(
            {
                "title": ws.title,
                "gridlines": ws.sheet_view.showGridLines,
                "freeze": ws.freeze_panes,
                "filter": ws.auto_filter.ref,
                "merged": sorted(str(r) for r in ws.merged_cells.ranges),
                "widths": _widths(ws),
                "heights": {str(k): v.height for k, v in sorted(ws.row_dimensions.items()) if v.height},
                "cells": cells,
            }
        )
    return {"sheets": sheets}


def pdf(data: bytes) -> dict[str, Any]:
    """Each page's size, fonts, and its drawing commands (as a digest: the Python writer
    issues the same commands as pdfkit, in the same order)."""
    import hashlib

    from pypdf import PdfReader

    pages = []
    for p in PdfReader(io.BytesIO(data)).pages:
        fonts = p["/Resources"].get("/Font", {})
        pages.append(
            {
                "size": [float(v) for v in p.mediabox],
                "fonts": {str(k): str(v.get_object()["/BaseFont"]) for k, v in fonts.items()},
                "content": hashlib.sha256(p.get_contents().get_data()).hexdigest(),
            }
        )
    return {"pages": pages}


_NS = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
}


def _attr(el: Any, name: str) -> Any:
    return None if el is None else el.get(name)


def _fill(sp_pr: Any) -> Any:
    """A shape's fill: a colour, "none", or None (inherited)."""
    if sp_pr is None:
        return None
    if sp_pr.find("a:noFill", _NS) is not None:
        return "none"
    clr = sp_pr.find("a:solidFill/a:srgbClr", _NS)
    return clr.get("val") if clr is not None else None


def _line(sp_pr: Any) -> Any:
    ln = None if sp_pr is None else sp_pr.find("a:ln", _NS)
    if ln is None:
        return None
    if ln.find("a:noFill", _NS) is not None:
        return "none"
    clr = ln.find("a:solidFill/a:srgbClr", _NS)
    return [ln.get("w"), clr.get("val") if clr is not None else None]


def _run(r_pr: Any) -> dict[str, Any]:
    if r_pr is None:
        return {}
    clr = r_pr.find("a:solidFill/a:srgbClr", _NS)
    latin = r_pr.find("a:latin", _NS)
    return {
        "sz": r_pr.get("sz"),
        "b": r_pr.get("b") in ("1", "true"),
        "i": r_pr.get("i") in ("1", "true"),
        "spc": r_pr.get("spc"),
        "color": clr.get("val") if clr is not None else None,
        "font": latin.get("typeface") if latin is not None else None,
    }


def _text_body(body: Any) -> Any:
    if body is None:
        return None
    bp = body.find("a:bodyPr", _NS)
    paras = []
    for p in body.findall("a:p", _NS):
        ppr = p.find("a:pPr", _NS)
        bullet = None
        if ppr is not None:
            if ppr.find("a:buChar", _NS) is not None:
                bullet = ["char", ppr.find("a:buChar", _NS).get("char")]
            elif ppr.find("a:buAutoNum", _NS) is not None:
                bullet = ["number", ppr.find("a:buAutoNum", _NS).get("type")]
        spc_aft = None if ppr is None else ppr.find("a:spcAft/a:spcPts", _NS)
        runs = [[(r.findtext("a:t", namespaces=_NS) or ""), _run(r.find("a:rPr", _NS))] for r in p.findall("a:r", _NS)]
        fld = p.find("a:fld", _NS)
        paras.append(
            {
                "algn": _attr(ppr, "algn"),
                "lvl": _attr(ppr, "lvl"),
                "marL": _attr(ppr, "marL"),
                "indent": _attr(ppr, "indent"),
                "spcAft": spc_aft.get("val") if spc_aft is not None else None,
                "bullet": bullet,
                "runs": runs,
                "field": fld.get("type") if fld is not None else None,
            }
        )
    autofit = None
    if bp is not None:
        for tag in ("normAutofit", "spAutoFit"):
            if bp.find(f"a:{tag}", _NS) is not None:
                autofit = tag
    return {
        "wrap": _attr(bp, "wrap"),
        "anchor": _attr(bp, "anchor"),
        "insets": [_attr(bp, k) for k in ("lIns", "tIns", "rIns", "bIns")],
        "autofit": autofit,
        "paragraphs": paras,
    }


def _xfrm(el: Any) -> Any:
    off, ext = el.find(".//a:off", _NS), el.find(".//a:ext", _NS)
    return [int(off.get("x")), int(off.get("y")), int(ext.get("cx")), int(ext.get("cy"))] if off is not None else None


def _shape(sh: Any) -> dict[str, Any]:
    el = sh._element
    tag = el.tag.split("}")[1]
    if tag == "graphicFrame":
        frame = {"kind": "frame", "xfrm": _xfrm(el.find("p:xfrm", _NS))}
        if sh.has_table:
            tbl = el.find(".//a:tbl", _NS)
            frame["kind"] = "table"
            frame["cols"] = [int(g.get("w")) for g in tbl.findall("a:tblGrid/a:gridCol", _NS)]
            frame["rows"] = []
            for tr in tbl.findall("a:tr", _NS):
                cells = []
                for tc in tr.findall("a:tc", _NS):
                    tcpr = tc.find("a:tcPr", _NS)
                    borders = {}
                    for side in ("lnL", "lnR", "lnT", "lnB"):
                        b = None if tcpr is None else tcpr.find(f"a:{side}", _NS)
                        clr = None if b is None else b.find("a:solidFill/a:srgbClr", _NS)
                        borders[side] = None if b is None else [b.get("w"), clr.get("val") if clr is not None else None]
                    cells.append(
                        {
                            "span": tc.get("gridSpan"),
                            "hMerge": tc.get("hMerge"),
                            "fill": _fill(tcpr),
                            "margins": [_attr(tcpr, k) for k in ("marL", "marR", "marT", "marB")],
                            "borders": borders,
                            "text": _text_body(tc.find("a:txBody", _NS)),
                        }
                    )
                frame["rows"].append({"h": int(tr.get("h")), "cells": cells})
        if sh.has_chart:
            frame["kind"] = "chart"
            frame["chart"] = _chart(sh.chart._chartSpace)
        return frame
    sp_pr = el.find("p:spPr", _NS)
    geom = None if sp_pr is None else sp_pr.find("a:prstGeom", _NS)
    ph = el.find("p:nvSpPr/p:nvPr/p:ph", _NS)
    return {
        "kind": f"placeholder:{ph.get('type')}" if ph is not None else "shape",
        "xfrm": _xfrm(sp_pr) if sp_pr is not None and sp_pr.find("a:xfrm", _NS) is not None else None,
        "geom": None if geom is None else geom.get("prst"),
        "adj": [gd.get("fmla") for gd in geom.findall("a:avLst/a:gd", _NS)] if geom is not None else [],
        "fill": _fill(sp_pr),
        "line": _line(sp_pr),
        "text": _text_body(el.find("p:txBody", _NS)),
    }


def _chart(cs: Any) -> dict[str, Any]:
    plot = cs.find("c:chart/c:plotArea", _NS)
    kinds = [el for el in plot if el.tag.endswith("Chart")]
    out: dict[str, Any] = {"types": [k.tag.split("}")[1] for k in kinds]}
    k = kinds[0]

    def val(path: str, el: Any = None) -> Any:
        found = (k if el is None else el).find(path, _NS)
        return None if found is None else found.get("val")

    out |= {
        "barDir": val("c:barDir"),
        "grouping": val("c:grouping"),
        "varyColors": val("c:varyColors"),
        "holeSize": val("c:holeSize"),
        "gapWidth": val("c:gapWidth"),
        "overlap": val("c:overlap"),
    }
    series = []
    for ser in k.findall("c:ser", _NS):
        sp = ser.find("c:spPr", _NS)
        ln = None if sp is None else sp.find("a:ln", _NS)
        dlbls = ser.find("c:dLbls", _NS)
        marker = ser.find("c:marker", _NS)
        series.append(
            {
                "name": ser.findtext("c:tx//c:v", namespaces=_NS),
                "cats": [v.text for v in ser.findall("c:cat//c:pt/c:v", _NS)],
                "vals": [float(v.text) for v in ser.findall("c:val//c:pt/c:v", _NS)],
                "fill": _fill(sp),
                "line": None if ln is None else [ln.get("w"), _fill(ln)],
                "points": [
                    [_attr(d.find("c:idx", _NS), "val"), _fill(d.find("c:spPr", _NS))]
                    for d in ser.findall("c:dPt", _NS)
                ],
                "marker": None
                if marker is None
                else [_attr(marker.find("c:symbol", _NS), "val"), _attr(marker.find("c:size", _NS), "val")],
                "labels": None
                if dlbls is None
                else {
                    "fmt": _attr(dlbls.find("c:numFmt", _NS), "formatCode"),
                    "sz": _attr(dlbls.find(".//a:defRPr", _NS), "sz"),
                    "val": val("c:showVal", dlbls),
                    "pct": val("c:showPercent", dlbls),
                    "pos": val("c:dLblPos", dlbls),
                },
            }
        )
    out["series"] = series
    legend = cs.find("c:chart/c:legend", _NS)
    out["legend"] = (
        None
        if legend is None
        else [_attr(legend.find("c:legendPos", _NS), "val"), _attr(legend.find(".//a:defRPr", _NS), "sz")]
    )
    axes = []
    for ax in plot:
        if ax.tag.endswith("Ax"):
            grid = ax.find("c:majorGridlines/c:spPr/a:ln", _NS)
            axes.append(
                {
                    "type": ax.tag.split("}")[1],
                    "fmt": _attr(ax.find("c:numFmt", _NS), "formatCode"),
                    "sz": _attr(ax.find(".//a:defRPr", _NS), "sz"),
                    "grid": None if grid is None else [grid.get("w"), _fill(grid)],
                    "deleted": _attr(ax.find("c:delete", _NS), "val"),
                }
            )
    out["axes"] = axes
    return out


def pptx(data: bytes) -> dict[str, Any]:
    from pptx import Presentation

    prs = Presentation(io.BytesIO(data))

    def background(part: Any) -> Any:
        bg = part._element.find("p:cSld/p:bg", _NS)
        clr = None if bg is None else bg.find(".//a:srgbClr", _NS)
        return clr.get("val") if clr is not None else None

    slides = []
    for s in prs.slides:
        layout = s.slide_layout
        slides.append(
            {
                "background": background(s) or background(layout) or background(layout.slide_master),
                "layout": [_shape(sh) for sh in layout.shapes if not sh.is_placeholder],
                "shapes": [_shape(sh) for sh in s.shapes],
            }
        )
    return {"size": [prs.slide_width, prs.slide_height], "slides": slides}

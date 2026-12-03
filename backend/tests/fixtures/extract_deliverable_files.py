"""Writes deliverable_files.json: what is in each Excel, PDF and PowerPoint file the Next.js
code made for the sample results (node_modules/.cache/deliverable-vectors, written by
make_deliverable_vectors.mjs). Run from backend/ after that script:
    uv run python tests/fixtures/extract_deliverable_files.py"""

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

from tests import deliverable_files as read  # noqa: E402

CACHE = HERE.parents[2] / "node_modules" / ".cache" / "deliverable-vectors"
cases = json.loads((HERE / "deliverable_vectors.json").read_text(encoding="utf-8"))["cases"]
out: dict[str, dict] = {}
for name in cases:
    out[name] = {}
    for kind in ("xlsx", "pdf", "pptx"):
        reader = getattr(read, kind, None)
        if reader is not None:
            out[name][kind] = reader((CACHE / f"{name}.{kind}").read_bytes())
# Bytes, so the file keeps LF line endings on Windows too.
(HERE / "deliverable_files.json").write_bytes((json.dumps(out, ensure_ascii=False, indent=0) + "\n").encode("utf-8"))
print(f"wrote deliverable_files.json for {len(out)} results")

"""A fingerprint of the new stack's source, written into the image as .build-info.json
(read by the API's status endpoint). The same code gives the same short code wherever it
is computed; line endings are ignored, so a Windows checkout and a Linux one agree.

    python deploy/stack/fingerprint.py [ROOT]          prints {"fingerprint": ..., "files": n}
    python deploy/stack/fingerprint.py ROOT --list     one line per file, to diff two copies
"""

import hashlib
import json
import sys
from pathlib import Path

DIRS = ["backend/app", "backend/migrations", "frontend/src", "frontend/public"]
FILES = [
    "backend/pyproject.toml",
    "backend/uv.lock",
    "backend/alembic.ini",
    "frontend/package.json",
    "frontend/package-lock.json",
    "frontend/index.html",
    "frontend/vite.config.ts",
    "deploy/stack/Dockerfile",
]
SKIP = {"__pycache__", ".DS_Store", "node_modules", "dist"}


def files(root: Path) -> list[str]:
    out = [f for f in FILES if (root / f).is_file()]
    for d in DIRS:
        base = root / d
        if not base.is_dir():
            continue
        for p in base.rglob("*"):
            if p.is_file() and not (SKIP & set(p.relative_to(root).parts)) and p.suffix != ".pyc":
                out.append(p.relative_to(root).as_posix())
    return sorted(out)


def digest(root: Path, rel: str) -> str:
    return hashlib.sha256((root / rel).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    root = Path(args[0] if args else Path(__file__).resolve().parents[2])
    names = files(root)
    if "--list" in sys.argv:
        for n in names:
            print(digest(root, n)[:12], n)
        return
    h = hashlib.sha256()
    for n in names:
        h.update(f"{n}\0{digest(root, n)}\n".encode())
    print(json.dumps({"fingerprint": h.hexdigest()[:12], "files": len(names)}))


if __name__ == "__main__":
    main()

"""Serving the built React app from the API, so one container is the whole app.

/static/… are the app's own bundles (Vite's assetsDir, kept off /assets/…, which belongs
to apps opened through Agent Studio), /sdk/… the bridge script apps load, and any other
path that is not the API is a page of the single-page app: index.html, which the
browser-side router then shows. Registered last, after every API route.
"""

from pathlib import Path

import structlog
from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

log = structlog.get_logger(__name__)

# The page itself is never cached, so a new deploy is picked up on the next load; the
# bundles it points at carry a content hash in their names and can be kept for good.
NO_CACHE = {"cache-control": "no-cache"}


def mount_frontend(app: FastAPI, dist: str | None) -> None:
    if not dist:
        return
    root = Path(dist).resolve()
    index = root / "index.html"
    if not index.is_file():
        log.warning("frontend.missing", dist=str(root))
        return
    for name in ("static", "sdk"):
        if (root / name).is_dir():
            app.mount(f"/{name}", StaticFiles(directory=root / name), name=f"frontend-{name}")

    @app.get("/{path:path}", include_in_schema=False, response_model=None)
    async def page(path: str) -> Response:
        if path == "api" or path.startswith("api/"):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        # A file at the top of the build (favicon, robots.txt), never outside it.
        if path:
            f = (root / path).resolve()
            if f.is_file() and f.is_relative_to(root) and f.parent == root:
                return FileResponse(f)
        return FileResponse(index, headers=NO_CACHE)

    log.info("frontend.served", dist=str(root))

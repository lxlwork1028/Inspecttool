"""FastAPI entrypoint for InspectTool local web console."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.api import (
    auth_api,
    customers,
    devices,
    diag,
    inspections,
    offline_tools,
    reports,
    settings,
    templates_api,
    tools,
)
from app.config import EXCEL_TEMPLATE_FILE, STATIC_DIR, ensure_base_dirs
from app.logging_setup import setup_logging
from app.services import auth, excel_service, storage, tool_registry


@asynccontextmanager
async def lifespan(_: FastAPI):
    ensure_base_dirs()
    setup_logging()
    storage.load_settings()
    auth.ensure_users_initialized()
    tool_registry.ensure_default_presets(overwrite=False)
    if not EXCEL_TEMPLATE_FILE.exists():
        excel_service.generate_device_template(EXCEL_TEMPLATE_FILE)
    try:
        storage.auto_archive_all_customers(days=30)
    except Exception:
        pass
    yield


app = FastAPI(
    title="机房设备巡检工具 (InspectTool)",
    version=__version__,
    lifespan=lifespan,
)

# Register API routers
app.include_router(auth_api.router)
app.include_router(settings.router)
app.include_router(customers.router)
app.include_router(devices.router)
app.include_router(templates_api.router)
app.include_router(tools.router)
app.include_router(inspections.router)
app.include_router(diag.router)
app.include_router(offline_tools.router)
app.include_router(reports.router)

# Static frontend assets (100% offline, zero external CDN dependencies)
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.middleware("http")
async def _no_cache_static(request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
    return response


@app.get("/")
def serve_index():
    return FileResponse(STATIC_DIR / "index.html")

"""FastAPI entrypoint for the autonomous agent control plane."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import __version__
from .api import agents, approvals, bridge, company, health, jobs, living, operations, power, providers, workbench
from .auth import log_operator_write, validate_operator_config
from .config import get_settings
from .db import SessionLocal, init_db
from .scheduler import start_scheduler, stop_scheduler
from .services.checkpoint import resume_unfinished
from .services.mission_loader import seed_mission_job
from .services.operations import recover_load_checks

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("agent")

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    validate_operator_config(settings)
    settings.data_path.mkdir(parents=True, exist_ok=True)
    Path(settings.logs_dir).mkdir(parents=True, exist_ok=True)
    init_db()
    db = SessionLocal()
    try:
        recover_load_checks(db)
        if settings.legacy_mission_enabled:
            resumed = resume_unfinished(db)
            logger.info("Resumed %s unfinished legacy task(s) from checkpoint", len(resumed))
            job = seed_mission_job(db)
            if job:
                logger.info("Mission job ready id=%s title=%s", job.id, job.title)
    finally:
        db.close()
    start_scheduler()
    logger.info(
        "Agent control plane v%s ready — executor_mode=%s workspace=%s",
        __version__,
        settings.executor_mode,
        settings.workspace,
    )
    try:
        yield
    finally:
        stop_scheduler()


app = FastAPI(title="CloudOps Autodev Agent", version=__version__, lifespan=lifespan)


@app.exception_handler(RequestValidationError)
async def input_error(request: Request, exc: RequestValidationError):
    if request.url.path.startswith(("/api/workbench/", "/api/approvals/")):
        return JSONResponse({"detail": "Invalid request fields."}, status_code=422, headers={"Cache-Control": "no-store"})
    return await request_validation_exception_handler(request, exc)


@app.middleware("http")
async def audit_operator(request: Request, call_next):
    code = 500
    try:
        response = await call_next(request)
        code = response.status_code
        return response
    finally:
        log_operator_write(request, code)


app.include_router(health.router)
app.include_router(jobs.router)
app.include_router(approvals.router)
app.include_router(bridge.router)
app.include_router(living.router)
app.include_router(company.router)
app.include_router(power.router)
app.include_router(agents.router)
app.include_router(providers.router)
app.include_router(workbench.router)
app.include_router(operations.router)
app.include_router(operations.runner)

static_dir = BASE_DIR / "static"
static_dir.mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    settings = get_settings()
    template = "dashboard.html" if settings.legacy_mission_enabled else "agent_entry.html"
    return templates.TemplateResponse(request, template, {"console_url": settings.agent_console_url})

"""FastAPI application entry point.

Bind address is deliberately documented and enforced by the run scripts:
``127.0.0.1`` only.  The app itself does not open a public socket.
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api import job_manager, registry, router
from app.config import APP_NAME, APP_VERSION, ROOT, STATUS_LABEL, ensure_dirs
from app.errors import AppError

logger = logging.getLogger("layered")


@asynccontextmanager
async def lifespan(_: FastAPI):
    ensure_dirs()
    registry.refresh()
    yield
    unfinished = job_manager.shutdown(wait=True, timeout=10.0)
    if unfinished:
        logger.warning("有界关闭后仍有任务未退出: %s", ", ".join(unfinished))


app = FastAPI(title=APP_NAME, version=APP_VERSION, lifespan=lifespan)
app.include_router(router)
app.mount("/static", StaticFiles(directory=ROOT / "app" / "static"), name="static")


@app.exception_handler(AppError)
async def app_error_handler(_: Request, exc: AppError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content=exc.to_payload())


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": "VALIDATION_ERROR",
                "message": "请求参数不合法",
                "details": jsonable_encoder(exc.errors()),
            }
        },
    )


@app.exception_handler(Exception)
async def unhandled_error_handler(_: Request, exc: Exception) -> JSONResponse:
    logger.exception("unhandled error", exc_info=exc)
    return JSONResponse(
        status_code=500,
        content={"error": {"code": "INTERNAL_ERROR", "message": f"{type(exc).__name__}: {exc}"}},
    )


@app.get("/")
def index() -> FileResponse:
    return FileResponse(ROOT / "app" / "static" / "index.html")


@app.get("/api/meta")
def meta() -> dict:
    return {"app": APP_NAME, "version": APP_VERSION, "mode": STATUS_LABEL}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=8765, reload=False)

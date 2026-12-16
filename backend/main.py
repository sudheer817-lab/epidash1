"""EpiDash API. Run:  uvicorn backend.main:app --reload --port 8000   (docs at /docs)"""
from __future__ import annotations
import time, uuid
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from .seed import ensure_seed
from .routes import data, ops, admin


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_seed()
    yield


app = FastAPI(title="EpiDash API", version="1.0", lifespan=lifespan,
              description="AI-native epidemiological analytics. Demo uses SYNTHETIC data.")


@app.middleware("http")
async def correlation(request: Request, call_next):
    request.state.request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
    t = time.time()
    resp = await call_next(request)
    resp.headers["X-Request-ID"] = request.state.request_id
    resp.headers["X-Response-Time-ms"] = str(int((time.time() - t) * 1000))
    return resp


def _err(request: Request, status: int, code: str, message: str):
    rid = getattr(request.state, "request_id", "")
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message, "request_id": rid}, "detail": message},
                        headers={"X-Request-ID": rid})


@app.exception_handler(StarletteHTTPException)
async def http_exc(request: Request, exc: StarletteHTTPException):
    codes = {401: "unauthenticated", 403: "forbidden", 404: "not_found", 409: "version_conflict", 422: "invalid_input", 429: "rate_limited"}
    return _err(request, exc.status_code, codes.get(exc.status_code, "error"), str(exc.detail))


@app.exception_handler(RequestValidationError)
async def val_exc(request: Request, exc: RequestValidationError):
    msg = "; ".join(f"{'.'.join(str(x) for x in e['loc'][1:])}: {e['msg']}" for e in exc.errors())
    return _err(request, 422, "invalid_input", msg)


@app.exception_handler(Exception)
async def any_exc(request: Request, exc: Exception):
    return _err(request, 500, "internal_error", "Something went wrong on the server. Quote the request reference when reporting.")


@app.get("/health")
def health():
    return {"status": "ok"}


for r in (admin.router, data.router, ops.router):
    app.include_router(r)

"""FastAPI application exposing GET /health and POST /decide for Night Watch."""
from __future__ import annotations

from contextlib import asynccontextmanager
import os

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.sequencer import NightWatchEngine
from app.telemetry import telemetry
from app.validator import ValidationError, parse_json_body

engine = NightWatchEngine()


@asynccontextmanager
async def lifespan(app: FastAPI):
    telemetry.log(
        "server_startup",
        compiler_mode=engine.compiler.mode,
        llm_enabled=engine.compiler.llm.enabled,
    )
    yield
    await engine.compiler.llm.close()
    telemetry.log("server_shutdown")


app = FastAPI(title="Night Watch Fraud Engine", version="1.0.0", lifespan=lifespan)


@app.get("/health")
async def health() -> JSONResponse:
    return JSONResponse(status_code=200, content={"status": "ok"})


@app.post("/decide")
async def decide(request: Request) -> JSONResponse:
    raw_bytes = await request.body()
    try:
        payload = parse_json_body(raw_bytes)
        status, body = await engine.handle_event(payload)
        return JSONResponse(status_code=status, content=body)
    except ValidationError as exc:
        telemetry.log("validation_rejected", status=exc.status, code=exc.code, detail=exc.detail)
        return JSONResponse(status_code=exc.status, content={"error": exc.code})
    except Exception as exc:
        telemetry.log("unhandled_exception", error=str(exc))
        return JSONResponse(status_code=500, content={"error": "INTERNAL_ERROR"})

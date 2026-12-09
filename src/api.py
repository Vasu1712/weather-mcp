"""Read-only JSON API over the DuckDB warehouse, serving the web UI in web/.

Endpoints:
  GET  /api/boundaries       level=district|state                      GeoJSON + trust properties per region
  GET  /api/weather/region   region_id, start, end, as_of, weighting   hourly actual vs forecast + provenance
  GET  /api/weather/point    lat, lon, start, end, as_of               interpolated hourly series + provenance
  GET  /api/mcp/forecast     start, end, as_of                         hourly actual / predicted / baseline MCP
  GET  /api/health                                                     warehouse + agent status (UI header)
  POST /api/agent/chat       message, ui_context, history              Q&A agent answer + tools used + DQ flags

Query semantics (time windows, as-of modes, flags) live in weather_service.py, which the agent tools
(agent_tools.py) call too, so the map and the agent always agree.

Run:
    python3 src/api.py                                   # http://127.0.0.1:8010 (also serves web/dist if built)
    uvicorn api:app --app-dir src --reload --port 8010   # auto-reload while editing
"""

from __future__ import annotations

import os
from typing import Literal

from fastapi import FastAPI, Query, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import agent
import weather_service as svc
from config import BASE_DIR

app = FastAPI(
    title="India Weather & IEX MCP Platform API",
    description="Read-only access to the curated DuckDB warehouse (see weather_service.py for time semantics).",
    version="1.1.0",
)
app.add_middleware(GZipMiddleware, minimum_size=2048)


@app.exception_handler(svc.ServiceError)
def _service_error(_: Request, exc: svc.ServiceError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@app.get("/api/health")
def health() -> dict:
    return {**svc.health(), "agent": agent.status()}


@app.get("/api/boundaries")
def boundaries(level: Literal["district", "state"] = "district") -> dict:
    return svc.boundaries(level)


@app.get("/api/weather/region")
def weather_region(
    region_id: str,
    start: str | None = None,
    end: str | None = None,
    as_of: str | None = "latest",
    weighting: Literal["area", "pop"] = "area",
) -> dict:
    return svc.weather_region(region_id, start, end, as_of, weighting)


@app.get("/api/weather/point")
def weather_point(
    lat: float = Query(..., ge=-90, le=90),
    lon: float = Query(..., ge=-180, le=180),
    start: str | None = None,
    end: str | None = None,
    as_of: str | None = "latest",
) -> dict:
    return svc.weather_point(lat, lon, start, end, as_of)


@app.get("/api/mcp/forecast")
def mcp_forecast(start: str | None = None, end: str | None = None, as_of: str | None = "latest") -> dict:
    return svc.mcp_forecast(start, end, as_of)


class UIContext(BaseModel):
    """What the map shows right now; lets "here" / "this region" / "my pin" resolve without asking."""

    region_id: str | None = None
    lat: float | None = Field(default=None, ge=-90, le=90)
    lon: float | None = Field(default=None, ge=-180, le=180)
    start: str | None = None
    end: str | None = None
    as_of: str | None = None
    weighting: Literal["area", "pop"] | None = None


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)
    ui_context: UIContext | None = None
    history: list[ChatTurn] = Field(default_factory=list, max_length=20)


@app.post("/api/agent/chat")
def agent_chat(req: ChatRequest) -> dict:
    """Answer + mode ("llm" | "offline_fallback") + tools_used + deduplicated dq_flags (see agent.py)."""
    return agent.chat(
        req.message,
        req.ui_context.model_dump() if req.ui_context else None,
        [t.model_dump() for t in req.history],
    )


# Serve the production build of the web UI (npm run build -> web/dist) from the same origin.
_WEB_DIST = BASE_DIR / "web" / "dist"
if _WEB_DIST.is_dir():
    app.mount("/", StaticFiles(directory=_WEB_DIST, html=True), name="web")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", "8010")))

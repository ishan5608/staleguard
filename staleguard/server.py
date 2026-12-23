"""HTTP API + web UI.

Endpoints
  GET  /                      web UI
  GET  /api/health            mode, gateway reachability
  GET  /api/demo              the bundled demo answer
  GET  /api/samples           sample answers (pricing, versions, regulation, companies)
  POST /api/check             audit an answer -> CheckReport
  POST /api/check/stream      same, as Server-Sent Events (stage / claims / claim / report)
  POST /v1/chat/completions   OpenAI-compatible *guarded* completion: forwards the
                              request to Bifrost, audits the reply, and returns the
                              normal completion plus a `staleguard` report. Point any
                              OpenAI SDK at StaleGuard to add freshness checks with a
                              one-line base_url change.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
import json

from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from .config import settings
from .models import CheckReport, CheckRequest
from .pipeline import StaleGuard

ROOT = Path(__file__).parent
guard = StaleGuard(settings)


@asynccontextmanager
async def lifespan(_app):
    try:
        yield
    finally:
        await guard.aclose()


app = FastAPI(title="StaleGuard", version="0.1.0", lifespan=lifespan,
              description="Detect and fix stale claims in LLM answers using Tavily + Bifrost.")


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/api/health")
async def health():
    gateway = "not used (offline mode)"
    if guard.mode == "live":
        try:
            async with httpx.AsyncClient(timeout=3) as c:
                r = await c.get(settings.bifrost_url.rstrip("/") + "/health")
                gateway = "up" if r.status_code < 500 else f"status {r.status_code}"
        except httpx.HTTPError:
            gateway = "unreachable"
    return {"mode": guard.mode, "bifrost": gateway, "bifrost_url": settings.bifrost_url,
            "extract_model": settings.extract_model, "judge_model": settings.judge_model,
            "fallbacks": settings.fallbacks, "tavily": bool(settings.tavily_api_key)}


@app.get("/api/demo")
async def demo():
    return {"question": "What stack should I use for a new web project in 2026?",
            "answer": (ROOT.parent / "examples" / "demo_answer.txt").read_text().strip()
            if (ROOT.parent / "examples" / "demo_answer.txt").exists() else ""}


_SAMPLES = ROOT.parent / "examples" / "samples.json"


def _error_responses(*codes: int) -> dict[int | str, dict[str, Any]]:
    """OpenAPI `responses` entries for the HTTPException status codes an endpoint raises."""
    descriptions = {400: "Bad request", 503: "Service unavailable"}
    return {code: {"description": descriptions[code]} for code in codes}


@app.get("/api/samples")
async def samples():
    """Ready-made answers covering pricing, versions, regulation and company facts."""
    return json.loads(_SAMPLES.read_text()) if _SAMPLES.exists() else []


@app.post("/api/check/stream", responses=_error_responses(400))
async def check_stream(req: CheckRequest):
    """Same as /api/check, streamed as Server-Sent Events so the UI can show progress
    and each claim's verdict the moment it is ready."""
    if not req.answer.strip():
        raise HTTPException(400, "answer is empty")

    async def events():
        try:
            async for ev in guard.check_stream(req):
                yield f"event: {ev['type']}\ndata: {json.dumps(ev)}\n\n"
        except Exception as e:  # surface failures to the client instead of a dropped stream
            yield f"event: error\ndata: {json.dumps({'type': 'error', 'message': str(e)[:300]})}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/check", response_model=CheckReport, responses=_error_responses(400))
async def check(req: CheckRequest):
    if not req.answer.strip():
        raise HTTPException(400, "answer is empty")
    return await guard.check(req)


@app.post("/v1/chat/completions", responses=_error_responses(400, 503))
async def guarded_completion(request: Request):
    if guard.mode != "live":
        raise HTTPException(503, "Guarded completions need live mode (set TAVILY_API_KEY and run Bifrost).")
    body: dict[str, Any] = await request.json()
    opts = body.pop("staleguard", {}) or {}
    if body.get("stream"):
        raise HTTPException(400, "streaming is not supported by the guard endpoint")
    headers = {"Content-Type": "application/json"}
    for h in ("x-bf-vk", "authorization"):
        if h in request.headers:
            headers[h] = request.headers[h]
    async with httpx.AsyncClient(timeout=settings.request_timeout) as c:
        r = await c.post(settings.bifrost_url.rstrip("/") + "/v1/chat/completions", json=body, headers=headers)
    if r.status_code >= 400:
        return JSONResponse(r.json() if "json" in r.headers.get("content-type", "") else {"error": r.text},
                            status_code=r.status_code)
    data = r.json()
    answer = data["choices"][0]["message"].get("content") or ""
    question = next((m.get("content", "") for m in reversed(body.get("messages", []))
                     if m.get("role") == "user" and isinstance(m.get("content"), str)), "")
    report = await guard.check(CheckRequest(answer=answer, question=question,
                                            knowledge_date=opts.get("knowledge_date"),
                                            rewrite=bool(opts.get("rewrite", True))))
    if opts.get("replace_with_refreshed") and report.refreshed_answer:
        data["choices"][0]["message"]["content"] = report.refreshed_answer
    data["staleguard"] = report.model_dump(mode="json", exclude={"answer"})
    return JSONResponse(data, headers={"X-StaleGuard-Freshness": str(report.overall_freshness),
                                       "X-StaleGuard-Grade": report.grade})


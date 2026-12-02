from __future__ import annotations

import threading
from typing import Dict, Optional, Tuple

import uvicorn
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from turnstile_solve import TurnstileError, TurnstileSolver

app = FastAPI(title="turnstile-solve", version="1.0.0")

_pool: Dict[Tuple[str, str, bool], TurnstileSolver] = {}
_pool_lock = threading.Lock()


class SolveRequest(BaseModel):
    base_url: str = Field(..., description="site origin")
    site_key: str = Field(..., description="turnstile sitekey")
    web_page: Optional[str] = Field(None, description="page hosting the widget")
    headless: bool = Field(False, description="run chrome headless")
    timeout: float = Field(90.0, ge=10.0, le=600.0, description="solve timeout")
    keep_alive: bool = Field(True, description="reuse the warm browser")


class SolveResponse(BaseModel):
    token: str
    site_key: str
    web_page: str


class HealthResponse(BaseModel):
    status: str
    browsers: int


def _get_solver(site_key: str, page_url: str, headless: bool, timeout: float) -> TurnstileSolver:
    key = (site_key, page_url, headless)
    with _pool_lock:
        solver = _pool.get(key)
        if solver is not None and solver.running:
            return solver
        solver = TurnstileSolver(
            site_key=site_key,
            page_url=page_url,
            headless=headless,
            timeout=timeout,
        )
        _pool[key] = solver
        return solver


def _drop_solver(key: Tuple[str, str, bool]) -> None:
    with _pool_lock:
        solver = _pool.pop(key, None)
    if solver is not None:
        solver.stop()


@app.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    with _pool_lock:
        alive = sum(1 for solver in _pool.values() if solver.running)
    return HealthResponse(status="ok", browsers=alive)


@app.post("/solve", response_model=SolveResponse)
def solve_endpoint(payload: SolveRequest) -> SolveResponse:
    page_url = payload.web_page or payload.base_url
    key = (payload.site_key, page_url, payload.headless)
    solver = _get_solver(payload.site_key, page_url, payload.headless, payload.timeout)

    try:
        token = solver.get_token(timeout=payload.timeout)
    except TurnstileError as exc:
        if not payload.keep_alive:
            _drop_solver(key)
        raise HTTPException(status_code=502, detail=str(exc)) from None
    except Exception as exc:
        if not payload.keep_alive:
            _drop_solver(key)
        raise HTTPException(status_code=500, detail=str(exc) or "solver error") from None

    if not payload.keep_alive:
        _drop_solver(key)

    return SolveResponse(token=token, site_key=payload.site_key, web_page=page_url)


@app.delete("/browsers")
def shutdown_browsers() -> Dict[str, int]:
    with _pool_lock:
        solvers = list(_pool.values())
        _pool.clear()
    for solver in solvers:
        solver.stop()
    return {"stopped": len(solvers)}


@app.on_event("shutdown")
def shutdown_event() -> None:
    shutdown_browsers()


def main() -> None:
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="info")


if __name__ == "__main__":
    main()

# ruff: noqa: RUF001 -- Chinese UI copy.
"""Authenticated research endpoints; no quote fetching on page load."""

from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from . import evidence, service


class Experiment(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    symbol: str = Field(pattern=r"^\d{6}\.(SH|SZ|BJ)$")
    days: Literal[120, 240, 480] = 240
    capital: int = Field(default=10000, ge=1000, le=1000000)
    mode: Literal["local", "defensive"] = "local"
    fill: bool = True
    check: bool = False


def _error(exc):
    if isinstance(exc, service.BusyError):
        return HTTPException(409, "已有实验在运行，请稍后刷新记录")
    if isinstance(exc, evidence.EvidenceError):
        return HTTPException(422, str(exc))
    if isinstance(exc, FileNotFoundError):
        return HTTPException(404, "未找到实验")
    return HTTPException(503, "实验记录无法读取或保存，请检查本地研究目录")


def build_router():
    router = APIRouter(prefix="/api/custom/quant-lab", tags=["quant-lab"])

    @router.get("/history")
    def history(request: Request):
        try:
            return service.history(request.app.state.repo)
        except OSError as exc:
            raise _error(exc) from None

    @router.post("/run")
    async def run(request: Request, body: Experiment):
        try:
            return await service.run(request.app.state.repo, body.model_dump())
        except (OSError, ValueError, service.BusyError) as exc:
            raise _error(exc) from None

    @router.get("/records/{identifier}")
    def record(request: Request, identifier: str):
        try:
            repo = request.app.state.repo
            return service.present(repo, service.read(repo, identifier))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise _error(exc) from None

    @router.post("/records/{identifier}/observe")
    def observe(request: Request, identifier: str):
        try:
            return service.observe(request.app.state.repo, identifier)
        except (OSError, ValueError, KeyError, TypeError, service.BusyError) as exc:
            raise _error(exc) from None

    return router

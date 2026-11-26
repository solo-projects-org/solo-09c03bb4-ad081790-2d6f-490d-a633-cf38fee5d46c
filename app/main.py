"""FastAPI 入口: CTD 同压温差复标核对接口。"""
from __future__ import annotations

import math

from fastapi import FastAPI, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.core import SegmentSeries, recheck_job
from app.schemas import (
    RecheckRequest,
    RecheckResponse,
    Segment,
)

app = FastAPI(
    title="CTD 同压温差复标核对",
    version="1.0.0",
    description=(
        "接收一次作业的下放/回收两段记录(同一时钟上的压力与温度读数), "
        "对一组待核压力给出回收减下放的温差; 多次经过或缺数据时逐压力说明原因。"
    ),
)


def _json_safe(value):
    """把 NaN/Inf 等非有限浮点替换为字符串, 保证 422 响应可序列化。"""
    if isinstance(value, float) and not math.isfinite(value):
        return repr(value)
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


@app.exception_handler(RequestValidationError)
async def request_validation_handler(request, exc):
    try:
        detail = jsonable_encoder(exc.errors())
    except Exception:  # pragma: no cover - 兜底
        detail = str(exc)
    return JSONResponse(status_code=422, content={"detail": _json_safe(detail)})


def _to_series(segment: Segment) -> SegmentSeries:
    return SegmentSeries(
        pressure_times=[p.t for p in segment.pressure],
        pressure_values=[p.pressure for p in segment.pressure],
        temperature_times=[p.t for p in segment.temperature],
        temperature_values=[p.temperature for p in segment.temperature],
    )


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/api/v1/ctd/recheck", response_model=RecheckResponse)
def recheck(req: RecheckRequest) -> RecheckResponse:
    downcast = _to_series(req.downcast)
    upcast = _to_series(req.upcast)
    try:
        results = recheck_job(
            downcast=downcast,
            upcast=upcast,
            pressures=req.pressures,
            temp_lag=req.temp_lag_seconds,
            max_gap=req.max_interp_gap_seconds,
        )
    except ValueError as exc:
        # 时间戳未严格递增等输入问题
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return RecheckResponse(
        temp_lag_seconds=req.temp_lag_seconds,
        max_interp_gap_seconds=req.max_interp_gap_seconds,
        result_count=len(results),
        results=results,
    )

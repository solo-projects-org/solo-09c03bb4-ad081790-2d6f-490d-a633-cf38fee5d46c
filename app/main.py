"""FastAPI 入口: CTD 同压温差复标核对接口。"""
from __future__ import annotations

import json
import math
from decimal import Decimal

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.core import SegmentSeries, recheck_job
from app.schemas import (
    RecheckRequest,
    RecheckResponse,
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


def _parse_decimal_payload(raw: bytes):
    """按请求 JSON 中的十进制字面量解析, 数字保留为 Decimal。

    压力经过判定、插值时刻与温度样点的比较都必须基于调用方提交的十进制
    精确值, 不能先转成二进制浮点再比较(否则 0.1+0.2 之类的舍入会把恰好
    命中误判成缺温/超限)。字段结构与取值合法性仍由 RecheckRequest 校验。
    """
    try:
        return json.loads(raw, parse_float=Decimal, parse_int=Decimal)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=422, detail=f"请求体不是合法 JSON: {exc}") from exc


def _to_decimal_series(payload: dict, key: str) -> SegmentSeries:
    """从保留 Decimal 的原始 JSON 构造核心计算用的序列。"""
    segment = payload[key]
    return SegmentSeries(
        pressure_times=[p["t"] for p in segment["pressure"]],
        pressure_values=[p["pressure"] for p in segment["pressure"]],
        temperature_times=[p["t"] for p in segment["temperature"]],
        temperature_values=[p["temperature"] for p in segment["temperature"]],
    )


def _to_float(value):
    """把核心结果里的 Decimal 按响应模型的 float 字段类型转换。"""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {k: _to_float(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_float(v) for v in value]
    return value


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/api/v1/ctd/recheck", response_model=RecheckResponse)
async def recheck(request: Request, req: RecheckRequest) -> RecheckResponse:
    raw = await request.body()
    payload = _parse_decimal_payload(raw)

    downcast = _to_decimal_series(payload, "downcast")
    upcast = _to_decimal_series(payload, "upcast")
    try:
        results = recheck_job(
            downcast=downcast,
            upcast=upcast,
            pressures=payload["pressures"],
            temp_lag=payload["temp_lag_seconds"],
            max_gap=payload["max_interp_gap_seconds"],
        )
    except ValueError as exc:
        # 时间戳未严格递增等输入问题
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return RecheckResponse(
        temp_lag_seconds=req.temp_lag_seconds,
        max_interp_gap_seconds=req.max_interp_gap_seconds,
        result_count=len(results),
        # Decimal 数值按响应模型原字段类型(float)统一转换输出
        results=_to_float(results),
    )

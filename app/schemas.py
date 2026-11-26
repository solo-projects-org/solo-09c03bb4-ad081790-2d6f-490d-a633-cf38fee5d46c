"""FastAPI 请求/响应模型。"""
from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field, FiniteFloat


# ---------- 请求 ----------

class PressurePoint(BaseModel):
    t: FiniteFloat = Field(..., description="时间戳(秒), 段内严格递增")
    pressure: FiniteFloat = Field(..., description="压力(dbar)")


class TemperaturePoint(BaseModel):
    t: FiniteFloat = Field(..., description="时间戳(秒), 段内严格递增")
    temperature: FiniteFloat = Field(..., description="温度(°C)")


class Segment(BaseModel):
    """一段记录: 同一时钟上的压力读数与温度读数, 分开给出。"""

    pressure: List[PressurePoint] = Field(
        default_factory=list, description="压力读数序列"
    )
    temperature: List[TemperaturePoint] = Field(
        default_factory=list, description="温度读数序列"
    )


class RecheckRequest(BaseModel):
    downcast: Segment = Field(..., description="下放段记录")
    upcast: Segment = Field(..., description="回收段记录")
    pressures: List[FiniteFloat] = Field(
        ..., min_length=1, description="待核压力列表(dbar), 重复值只核对一次"
    )
    temp_lag_seconds: FiniteFloat = Field(
        ..., ge=0, description="温度滞后秒数: 在经过时刻上累加后查温度"
    )
    max_interp_gap_seconds: FiniteFloat = Field(
        ..., gt=0, description="允许的最大温度插值间隔(秒), 超过则不取值"
    )

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "downcast": {
                        "pressure": [
                            {"t": 0, "pressure": 0},
                            {"t": 1, "pressure": 50},
                            {"t": 2, "pressure": 100},
                        ],
                        "temperature": [
                            {"t": 0, "temperature": 20.0},
                            {"t": 1, "temperature": 17.5},
                            {"t": 2, "temperature": 15.0},
                        ],
                    },
                    "upcast": {
                        "pressure": [
                            {"t": 10, "pressure": 100},
                            {"t": 11, "pressure": 50},
                            {"t": 12, "pressure": 0},
                        ],
                        "temperature": [
                            {"t": 10, "temperature": 15.5},
                            {"t": 11, "temperature": 18.0},
                            {"t": 12, "temperature": 20.5},
                        ],
                    },
                    "pressures": [50, 100],
                    "temp_lag_seconds": 1.0,
                    "max_interp_gap_seconds": 2.0,
                }
            ]
        }
    }


# ---------- 响应 ----------

class CrossingOut(BaseModel):
    time: float = Field(..., description="经过时刻(秒)")
    kind: str = Field(
        ..., description="经过方式: linear=相邻点线性插值, exact=采样点恰好命中, dwell=恒压停留"
    )
    pressure_points: List[PressurePoint] = Field(..., description="用到的压力记录")


class SegmentReport(BaseModel):
    crossing_count: int = Field(..., description="经过次数(只由压力记录决定)")
    crossing_times: List[float] = Field(..., description="各次经过时刻(最多列 50 个)")
    crossing_times_truncated: bool = Field(..., description="经过时刻是否因过多被截断")
    has_dwell_crossing: bool = Field(..., description="是否含恒压停留经过")
    crossing: Optional[CrossingOut] = Field(
        None, description="恰好经过一次时的经过明细"
    )
    temperature_query_time: Optional[float] = Field(
        None, description="温度查询时刻 = 经过时刻 + 滞后秒数"
    )
    temperature: Optional[float] = Field(None, description="取到的温度(°C)")
    temperature_points: Optional[List[TemperaturePoint]] = Field(
        None, description="用到的温度记录"
    )
    temperature_error: Optional[str] = Field(
        None, description="温度取值失败原因(间隔超限/超范围不外推/无记录)"
    )


class PressureResult(BaseModel):
    pressure: float = Field(..., description="待核压力(dbar)")
    status: str = Field(..., description="ok=给出温差; no_delta=不给温差")
    delta_temperature: Optional[float] = Field(
        None, description="回收减下放的温差(°C), 仅 status=ok 时给出"
    )
    reason: Optional[str] = Field(
        None, description="不给温差的原因(多次经过/缺数据等), 逐压力说明"
    )
    downcast: SegmentReport
    upcast: SegmentReport


class RecheckResponse(BaseModel):
    temp_lag_seconds: float
    max_interp_gap_seconds: float
    result_count: int
    results: List[PressureResult]

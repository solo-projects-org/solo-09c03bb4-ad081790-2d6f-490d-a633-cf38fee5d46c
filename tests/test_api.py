"""接口测试: HTTP 层行为与输入校验。"""
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _valid_body():
    return {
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
        "pressures": [50, 100, 300],
        "temp_lag_seconds": 1.0,
        "max_interp_gap_seconds": 2.0,
    }


def test_health():
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_recheck_ok():
    resp = client.post("/api/v1/ctd/recheck", json=_valid_body())
    assert resp.status_code == 200
    data = resp.json()
    assert data["result_count"] == 3
    by_pressure = {r["pressure"]: r for r in data["results"]}

    r50 = by_pressure[50]
    assert r50["status"] == "ok"
    # 下放 t=1 经过 50, 查 t=2 -> 15.0; 回收 t=11 经过, 查 t=12 -> 20.5
    assert r50["delta_temperature"] == 20.5 - 15.0
    assert r50["downcast"]["crossing"]["kind"] == "exact"

    r100 = by_pressure[100]
    # 下放段 t=2 恰好命中 100, 查询时刻 2+1=3 超出温度记录范围 [0,2] -> 缺温
    assert r100["status"] == "no_delta"
    assert r100["downcast"]["crossing_count"] == 1  # 缺温也照算经过次数
    assert "不外推" in r100["reason"]

    r300 = by_pressure[300]
    assert r300["status"] == "no_delta"
    assert "未经过" in r300["reason"]


def test_recheck_422_on_empty_pressures():
    body = _valid_body()
    body["pressures"] = []
    resp = client.post("/api/v1/ctd/recheck", json=body)
    assert resp.status_code == 422


def test_recheck_422_on_negative_lag():
    body = _valid_body()
    body["temp_lag_seconds"] = -1
    resp = client.post("/api/v1/ctd/recheck", json=body)
    assert resp.status_code == 422


def test_recheck_422_on_zero_max_gap():
    body = _valid_body()
    body["max_interp_gap_seconds"] = 0
    resp = client.post("/api/v1/ctd/recheck", json=body)
    assert resp.status_code == 422


def test_recheck_422_on_non_increasing_time():
    body = _valid_body()
    body["downcast"]["pressure"] = [
        {"t": 0, "pressure": 0},
        {"t": 0, "pressure": 50},
    ]
    resp = client.post("/api/v1/ctd/recheck", json=body)
    assert resp.status_code == 422
    assert "严格递增" in resp.json()["detail"]


def test_recheck_422_on_nan_target():
    resp = client.post(
        "/api/v1/ctd/recheck",
        content=b'{"downcast": {"pressure": [], "temperature": []},'
        b'"upcast": {"pressure": [], "temperature": []},'
        b'"pressures": [NaN], "temp_lag_seconds": 1, "max_interp_gap_seconds": 2}',
        headers={"content-type": "application/json"},
    )
    assert resp.status_code == 422


def test_recheck_interpolated_query_hits_temp_sample_decimal():
    # 回归缺陷 1: 压力插值经过时刻 + 滞后, 按请求 JSON 的十进制值恰好命中
    # 温度样点(若按二进制浮点, 查询时刻会变成 0.21000000000000002 被误判超范围)。
    body = {
        "downcast": {
            "pressure": [{"t": 0, "pressure": 0}, {"t": 1, "pressure": 10}],
            "temperature": [
                {"t": 0, "temperature": 20.0},
                {"t": 0.21, "temperature": 18.0},
            ],
        },
        "upcast": {
            "pressure": [{"t": 10, "pressure": 10}, {"t": 11, "pressure": 0}],
            "temperature": [
                {"t": 10, "temperature": 15.0},
                {"t": 11.19, "temperature": 13.0},
            ],
        },
        "pressures": [0.1],
        "temp_lag_seconds": 0.2,
        "max_interp_gap_seconds": 1.0,
    }
    resp = client.post("/api/v1/ctd/recheck", json=body)
    assert resp.status_code == 200
    (res,) = resp.json()["results"]
    assert res["status"] == "ok"
    down = res["downcast"]
    assert down["crossing"]["time"] == 0.01
    assert down["temperature_query_time"] == 0.21
    # 恰好命中样点: 依据只列该一条温度记录, 取值就是该读数
    assert down["temperature_points"] == [{"t": 0.21, "temperature": 18.0}]
    assert down["temperature"] == 18.0
    assert res["upcast"]["temperature_points"] == [
        {"t": 11.19, "temperature": 13.0}
    ]
    assert res["delta_temperature"] == 13.0 - 18.0


def test_recheck_gap_equal_to_limit_allowed_decimal():
    # 回归缺陷 2: 温度采样间隔按十进制恰好等于上限(0.3s)时允许插值;
    # 旧实现按二进制浮点得到 0.30000000000000004 > 0.3, 误报超限。
    body = {
        "downcast": {
            "pressure": [{"t": 0, "pressure": 0}, {"t": 1, "pressure": 10}],
            "temperature": [
                {"t": 0.1, "temperature": 20.0},
                {"t": 0.4, "temperature": 17.0},
            ],
        },
        "upcast": {
            "pressure": [{"t": 10, "pressure": 10}, {"t": 11, "pressure": 0}],
            "temperature": [
                {"t": 10.5, "temperature": 15.0},
                {"t": 10.8, "temperature": 12.0},
            ],
        },
        "pressures": [2.5],
        "temp_lag_seconds": 0,
        "max_interp_gap_seconds": 0.3,
    }
    resp = client.post("/api/v1/ctd/recheck", json=body)
    assert resp.status_code == 200
    (res,) = resp.json()["results"]
    assert res["status"] == "ok"
    assert res["downcast"]["temperature"] == 18.5
    # 采样依据与实际取值一致: 列出间隔两侧的两条温度记录
    assert res["downcast"]["temperature_points"] == [
        {"t": 0.1, "temperature": 20.0},
        {"t": 0.4, "temperature": 17.0},
    ]
    assert res["upcast"]["temperature"] == 12.5


def test_recheck_gap_strictly_over_limit_rejected_decimal():
    # 同一组数据, 上限收紧到 0.29s: 间隔严格超限, 仍不给温差
    body = {
        "downcast": {
            "pressure": [{"t": 0, "pressure": 0}, {"t": 1, "pressure": 10}],
            "temperature": [
                {"t": 0.1, "temperature": 20.0},
                {"t": 0.4, "temperature": 17.0},
            ],
        },
        "upcast": {
            "pressure": [{"t": 10, "pressure": 10}, {"t": 11, "pressure": 0}],
            "temperature": [
                {"t": 10.5, "temperature": 15.0},
                {"t": 10.8, "temperature": 12.0},
            ],
        },
        "pressures": [2.5],
        "temp_lag_seconds": 0,
        "max_interp_gap_seconds": 0.29,
    }
    resp = client.post("/api/v1/ctd/recheck", json=body)
    assert resp.status_code == 200
    (res,) = resp.json()["results"]
    assert res["status"] == "no_delta"
    assert "超过允许的最大插值间隔" in res["reason"]
    assert res["downcast"]["crossing_count"] == 1


def test_recheck_distinct_decimal_times_not_merged():
    # 查询时刻真正略超末条温度样点时仍判超范围: 不把不同时刻当同值。
    # 用原始 JSON 文本提交, 保留长十进制字面量(0.25 vs 0.24999999999999999)。
    body = (
        b'{"downcast": {"pressure": [{"t": 0, "pressure": 0}, {"t": 1, "pressure": 10}],'
        b' "temperature": [{"t": 0, "temperature": 20.0},'
        b' {"t": 0.24999999999999999, "temperature": 18.0}]},'
        b' "upcast": {"pressure": [{"t": 10, "pressure": 10}, {"t": 11, "pressure": 0}],'
        b' "temperature": [{"t": 10, "temperature": 15.0},'
        b' {"t": 10.75, "temperature": 13.0}]},'
        b' "pressures": [2.5], "temp_lag_seconds": 0, "max_interp_gap_seconds": 5}'
    )
    resp = client.post(
        "/api/v1/ctd/recheck",
        content=body,
        headers={"content-type": "application/json"},
    )
    assert resp.status_code == 200
    (res,) = resp.json()["results"]
    assert res["status"] == "no_delta"
    assert "不外推" in res["reason"]


def test_recheck_preserves_field_types_and_validation():
    # 字段与校验规则不变: 422 路径仍由 pydantic 模型把关; 200 响应字段类型不变。
    body = _valid_body()
    resp = client.post("/api/v1/ctd/recheck", json=body)
    assert resp.status_code == 200
    data = resp.json()
    assert set(data) == {
        "temp_lag_seconds", "max_interp_gap_seconds", "result_count", "results",
    }
    r = data["results"][0]
    assert isinstance(r["pressure"], float)
    assert isinstance(r["downcast"]["crossing_times"], list)
    assert isinstance(r["downcast"]["crossing_times_truncated"], bool)

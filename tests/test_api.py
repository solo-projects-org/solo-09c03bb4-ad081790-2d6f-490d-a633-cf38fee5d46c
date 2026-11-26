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

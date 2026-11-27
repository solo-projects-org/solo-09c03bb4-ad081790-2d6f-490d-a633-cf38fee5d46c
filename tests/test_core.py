"""核心算法测试: 经过判定、恒压停留、温度取值、批量一致性。"""
import random
from decimal import Decimal

import pytest

from app.core import (
    KIND_DWELL,
    KIND_EXACT,
    KIND_LINEAR,
    SegmentSeries,
    find_crossings_batch,
    interpolate_temperature,
    recheck_job,
)

D = Decimal


# ---------- find_crossings_batch ----------


def test_linear_crossing_interpolates_time():
    events = find_crossings_batch([0, 1, 2, 3], [0, 10, 20, 30], [15])
    assert len(events[15]) == 1
    c = events[15][0]
    assert c.kind == KIND_LINEAR
    assert float(c.time) == pytest.approx(1.5)
    assert c.points == ((D(1), D(10)), (D(2), D(20)))


def test_exact_hit_counts_only_once():
    # 采样点恰好等于目标压力: 相邻两个区间共享该点, 只算一次
    events = find_crossings_batch([0, 1, 2], [98, 100, 102], [100])
    assert len(events[100]) == 1
    c = events[100][0]
    assert c.kind == KIND_EXACT
    assert c.time == D(1)
    assert c.points == ((D(1), D(100)),)


def test_dwell_counts_multiple():
    # 恒压停留: 连续 3 个采样点等于目标压力 -> 3 次经过
    events = find_crossings_batch([0, 1, 2, 3, 4], [98, 100, 100, 100, 102], [100])
    assert len(events[100]) == 3
    assert all(c.kind == KIND_DWELL for c in events[100])
    assert [c.time for c in events[100]] == [D(1), D(2), D(3)]


def test_no_crossing_when_target_out_of_range():
    events = find_crossings_batch([0, 1, 2], [10, 20, 30], [5, 35])
    assert events[5] == []
    assert events[35] == []


def test_oscillation_counts_each_pass():
    events = find_crossings_batch([0, 1, 2, 3, 4], [0, 10, 0, 10, 0], [5])
    assert [float(c.time) for c in events[5]] == pytest.approx([0.5, 1.5, 2.5, 3.5])


def test_exact_hit_at_series_boundary():
    events = find_crossings_batch([0, 1, 2], [100, 90, 80], [100])
    assert len(events[100]) == 1
    assert events[100][0].kind == KIND_EXACT
    assert events[100][0].time == D(0)


def _naive_crossing_times(times, pressures, target):
    """逐压力重扫的朴素实现, 用于交叉验证批量实现。"""
    from decimal import localcontext

    from app.core import _DECIMAL_PRECISION

    out = []
    n = len(times)
    i = 0
    while i < n:
        j = i
        while j + 1 < n and pressures[j + 1] == pressures[i]:
            j += 1
        if pressures[i] == target:
            out.extend(times[k] for k in range(i, j + 1))
        i = j + 1
    with localcontext() as ctx:
        # 与批量实现使用同一十进制精度, 保证除不尽时舍入逐位一致
        ctx.prec = _DECIMAL_PRECISION
        for i in range(n - 1):
            p0, p1 = pressures[i], pressures[i + 1]
            if (p0 - target) * (p1 - target) < 0:
                out.append(
                    times[i]
                    + (target - p0) / (p1 - p0) * (times[i + 1] - times[i])
                )
    return sorted(out)


def test_batch_matches_naive_per_target_scan():
    rng = random.Random(20261126)
    for _ in range(50):
        n = rng.randint(2, 60)
        times = [D(t) for t in sorted(rng.sample(range(1000), n))]
        # 小取值集合制造精确命中与恒压停留
        pressures = [D(rng.choice([0, 10, 20, 30, 40, 50, 50, 50])) for _ in range(n)]
        targets = [D(t) for t in (0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 60)]
        batch = find_crossings_batch(times, pressures, targets)
        for target in targets:
            expected = _naive_crossing_times(times, pressures, target)
            got = [c.time for c in batch[target]]
            # 同样的十进制线性插值, 结果必须逐位一致
            assert got == expected, (times, pressures, target)


# ---------- interpolate_temperature ----------


def test_temperature_linear_interpolation():
    value, points, error = interpolate_temperature([0, 10], [20, 10], 5, 10)
    assert error is None
    assert float(value) == pytest.approx(15)
    assert points == [(D(0), D(20)), (D(10), D(10))]


def test_temperature_exact_sample():
    value, points, error = interpolate_temperature([0, 10], [20, 10], 10, 5)
    assert error is None
    assert value == D(10)
    assert points == [(D(10), D(10))]


def test_temperature_gap_over_limit_rejected():
    value, points, error = interpolate_temperature([0, 10], [20, 10], 5, 9.9)
    assert value is None and points == []
    assert "超过允许的最大插值间隔" in error


def test_temperature_gap_at_limit_allowed():
    value, _, error = interpolate_temperature([0, 10], [20, 10], 5, 10)
    assert error is None
    assert float(value) == pytest.approx(15)


def test_temperature_no_extrapolation():
    for q in (-0.1, 10.1):
        value, _, error = interpolate_temperature([0, 10], [20, 10], q, 100)
        assert value is None
        assert "不外推" in error


def test_temperature_empty_series():
    value, _, error = interpolate_temperature([], [], 1, 10)
    assert value is None
    assert "无温度记录" in error


def test_temperature_gap_at_limit_with_decimal_inputs():
    # 回归: 十进制声明的间隔 0.3s 恰好等于上限时必须允许插值;
    # 旧实现按二进制浮点算得 0.30000000000000004 > 0.3, 误报超限。
    value, points, error = interpolate_temperature(
        ["0.1", "0.4"], [20.0, 17.0], "0.25", "0.3"
    )
    assert error is None
    assert value == D("18.5")
    assert points == [(D("0.1"), D("20.0")), (D("0.4"), D("17.0"))]


def test_temperature_gap_strictly_over_limit_rejected():
    # 间隔严格大于上限仍拒绝
    value, _, error = interpolate_temperature(
        ["0.1", "0.4"], [20.0, 17.0], "0.25", "0.29"
    )
    assert value is None
    assert "超过允许的最大插值间隔" in error


def test_temperature_interpolated_query_hits_sample_exactly():
    # 回归: 插值得到的查询时刻与温度样点十进制精确相等时, 必须直接取该样点,
    # 旧实现的二进制浮点把查询时刻抬高为 0.21000000000000002, 误判超范围缺温。
    # 压力 0->10 跨越 0->1s, 目标 0.1 => 经过 0.01s, 滞后 0.2s => 查询 0.21s。
    events = find_crossings_batch(["0", "1"], ["0", "10"], ["0.1"])
    query_time = events[D("0.1")][0].time + D("0.2")
    assert query_time == D("0.21")
    value, points, error = interpolate_temperature(
        ["0", "0.21"], [20.0, 18.0], query_time, "1"
    )
    assert error is None
    assert value == D("18.0")
    assert points == [(D("0.21"), D("18.0"))]


def test_temperature_distinct_decimal_values_not_merged():
    # 不同的时刻不能被当成同值: 0.21 与 0.21000000000000002 在十进制下不同,
    # 后者严格超出末条样点, 仍按超范围处理(不做容差合并)。
    value, _, error = interpolate_temperature(
        ["0", "0.21"], [20.0, 18.0], "0.21000000000000002", "1"
    )
    assert value is None
    assert "不外推" in error


# ---------- recheck_job ----------


def _job(down_p, down_t, up_p, up_t, pressures, lag=1.0, gap=2.0):
    down = SegmentSeries(
        [t for t, _ in down_p], [p for _, p in down_p],
        [t for t, _ in down_t], [v for _, v in down_t],
    )
    up = SegmentSeries(
        [t for t, _ in up_p], [p for _, p in up_p],
        [t for t, _ in up_t], [v for _, v in up_t],
    )
    return recheck_job(down, up, pressures, lag, gap)


def _simple_profile():
    down_p = [(0, 0), (1, 50), (2, 100), (3, 150), (4, 200)]
    down_t = [(0, 20.0), (1, 17.5), (2, 15.0), (3, 12.5), (4, 10.0)]
    up_p = [(10, 200), (11, 150), (12, 100), (13, 50), (14, 0)]
    up_t = [(10, 10.5), (11, 13.0), (12, 15.5), (13, 18.0), (14, 20.5)]
    return down_p, down_t, up_p, up_t


def test_recheck_ok_delta_is_upcast_minus_downcast():
    down_p, down_t, up_p, up_t = _simple_profile()
    (res,) = _job(down_p, down_t, up_p, up_t, [100], lag=1.0, gap=2.0)
    assert res["status"] == "ok"
    # 下放 t=2 经过, 查 t=3 -> 12.5; 回收 t=12 经过, 查 t=13 -> 18.0
    assert float(res["delta_temperature"]) == pytest.approx(18.0 - 12.5)
    assert res["downcast"]["crossing"]["time"] == D(2)
    assert res["upcast"]["crossing"]["time"] == D(12)
    assert res["downcast"]["temperature_query_time"] == D(3)
    assert res["upcast"]["temperature_query_time"] == D(13)
    # 返回用到的压力、温度记录
    assert res["downcast"]["crossing"]["pressure_points"] == [
        {"t": D(2), "pressure": D(100)}
    ]
    assert res["upcast"]["temperature_points"] == [
        {"t": D(13), "temperature": D("18.0")}
    ]


def test_recheck_linear_crossing_uses_lag():
    down_p, down_t, up_p, up_t = _simple_profile()
    (res,) = _job(down_p, down_t, up_p, up_t, [60], lag=1.0, gap=2.0)
    assert res["status"] == "ok"
    # 下放: t=1(50)->t=2(100), tc=1.2, 查 t=2.2 -> 15 + 0.2*(12.5-15) = 14.5
    # 回收: t=12(100)->t=13(50), tc=12.8, 查 t=13.8 -> 18 + 0.8*(20.5-18) = 20.0
    assert float(res["downcast"]["crossing"]["time"]) == pytest.approx(1.2)
    assert float(res["downcast"]["temperature"]) == pytest.approx(14.5)
    assert float(res["upcast"]["temperature"]) == pytest.approx(20.0)
    assert float(res["delta_temperature"]) == pytest.approx(5.5)


def test_recheck_no_crossing_gives_reason():
    down_p, down_t, up_p, up_t = _simple_profile()
    (res,) = _job(down_p, down_t, up_p, up_t, [250])
    assert res["status"] == "no_delta"
    assert res["delta_temperature"] is None
    assert "下放段未经过该压力" in res["reason"]
    assert "回收段未经过该压力" in res["reason"]
    assert res["downcast"]["crossing_count"] == 0


def test_recheck_multiple_crossings_gives_reason():
    down_p = [(0, 0), (1, 100), (2, 0), (3, 100), (4, 0)]
    down_t = [(0, 1.0), (1, 2.0), (2, 3.0), (3, 4.0), (4, 5.0)]
    up_p = [(10, 0), (11, 100), (12, 0)]
    up_t = [(10, 1.0), (11, 2.0), (12, 3.0)]
    (res,) = _job(down_p, down_t, up_p, up_t, [50])
    assert res["status"] == "no_delta"
    assert "下放段多次经过该压力(4 次)" in res["reason"]
    assert res["downcast"]["crossing_count"] == 4
    assert res["upcast"]["crossing_count"] == 2  # 回收段也两次经过
    assert "回收段多次经过该压力(2 次)" in res["reason"]


def test_recheck_dwell_reported_as_multiple():
    down_p = [(0, 0), (1, 100), (2, 100), (3, 100), (4, 200)]
    down_t = [(0, 1.0), (1, 2.0), (2, 3.0), (3, 4.0), (4, 5.0)]
    up_p = [(10, 200), (11, 100), (12, 0)]
    up_t = [(10, 5.0), (11, 4.0), (12, 3.0)]
    (res,) = _job(down_p, down_t, up_p, up_t, [100])
    assert res["status"] == "no_delta"
    assert res["downcast"]["crossing_count"] == 3
    assert res["downcast"]["has_dwell_crossing"] is True
    assert "恒压停留" in res["reason"]


def test_recheck_missing_temperature_still_counts_crossing():
    down_p, down_t, up_p, up_t = _simple_profile()
    # 目标 0: 两段的边界采样点恰好命中, 经过次数照算;
    # 回收段经过时刻 t=14, 加滞后 1s -> 15 超出温度记录范围 -> 缺温不给温差
    (res,) = _job(down_p, down_t, up_p, up_t, [0], lag=1.0, gap=2.0)
    assert res["status"] == "no_delta"
    assert res["downcast"]["crossing_count"] == 1
    assert res["upcast"]["crossing_count"] == 1
    assert "不外推" in res["reason"]
    assert res["upcast"]["temperature_error"] is not None


def test_recheck_temperature_gap_over_limit():
    down_p = [(0, 0), (1, 100), (2, 200)]
    down_t = [(0, 20.0), (10, 10.0)]  # 间隔 10s
    up_p = [(20, 200), (21, 100), (22, 0)]
    up_t = [(20, 10.0), (21, 12.0), (22, 14.0)]
    (res,) = _job(down_p, down_t, up_p, up_t, [100], lag=0.5, gap=2.0)
    assert res["status"] == "no_delta"
    assert "超过允许的最大插值间隔" in res["reason"]
    assert res["downcast"]["crossing_count"] == 1


def test_recheck_duplicate_targets_checked_once():
    down_p, down_t, up_p, up_t = _simple_profile()
    results = _job(down_p, down_t, up_p, up_t, [100, 100, 60, 100])
    assert [r["pressure"] for r in results] == [D(100), D(60)]


def test_recheck_decimal_duplicates_are_exact_match():
    # 十进制下 100、100.0、100.00 是同值, 只核对一次; 100 与 100.01 不合并。
    down_p, down_t, up_p, up_t = _simple_profile()
    results = _job(
        down_p, down_t, up_p, up_t,
        ["100", "100.0", "100.00", "250.01"], lag=1.0, gap=2.0,
    )
    assert [r["pressure"] for r in results] == [D("100"), D("250.01")]
    assert results[0]["pressure"] == D("100.00")  # 十进制精确相等
    assert results[1]["status"] == "no_delta"     # 250.01 超出记录范围, 未经过
    assert "未经过该压力" in results[1]["reason"]


def test_recheck_interpolated_query_exactly_hits_temperature_sample():
    # 回归缺陷 1: 压力插值经过时刻 + 滞后, 十进制恰好等于温度样点时刻,
    # 必须取该样点给温差, 不得误判缺温。
    down = SegmentSeries(
        ["0", "1"], ["0", "10"],
        ["0", "0.21"], ["20.0", "18.0"],
    )
    up = SegmentSeries(
        ["10", "11"], ["10", "0"],
        ["10", "11.19"], ["15.0", "13.0"],
    )
    # 目标 0.1: 下放经过 0.01s、回收经过 10.99s, 加滞后 0.2s 后
    # 查询时刻分别为 0.21 / 11.19, 均十进制精确命中末条温度样点。
    (res,) = recheck_job(down, up, ["0.1"], D("0.2"), D("1"))
    assert res["status"] == "ok"
    assert res["downcast"]["crossing"]["kind"] == KIND_LINEAR
    assert res["downcast"]["crossing"]["time"] == D("0.01")
    assert res["downcast"]["temperature_query_time"] == D("0.21")
    # 恰好命中: 采样依据只有该温度样点一条
    assert res["downcast"]["temperature_points"] == [
        {"t": D("0.21"), "temperature": D("18.0")}
    ]
    assert res["downcast"]["temperature"] == D("18.0")
    assert res["upcast"]["temperature_query_time"] == D("11.19")
    assert res["upcast"]["temperature_points"] == [
        {"t": D("11.19"), "temperature": D("13.0")}
    ]
    assert res["upcast"]["temperature"] == D("13.0")
    assert res["delta_temperature"] == D("-5.0")


def test_recheck_gap_equal_to_limit_interpolates():
    # 回归缺陷 2: 温度采样间隔(十进制 0.3s)恰好等于上限 0.3s 时允许插值。
    down = SegmentSeries(
        ["0", "1"], ["0", "10"],
        ["0.1", "0.4"], ["20.0", "17.0"],
    )
    up = SegmentSeries(
        ["10", "11"], ["10", "0"],
        ["10.5", "10.8"], ["15.0", "12.0"],
    )
    # 目标 2.5 => 经过 0.25s(下放)/10.75s(回收), 滞后 0 => 查询时刻落在
    # 各自温度间隔的中点; 间隔十进制 0.3s, 恰好等于上限。
    (res,) = recheck_job(down, up, ["2.5"], D("0"), D("0.3"))
    assert res["status"] == "ok"
    assert res["downcast"]["temperature"] == D("18.5")
    assert res["downcast"]["temperature_points"] == [
        {"t": D("0.1"), "temperature": D("20.0")},
        {"t": D("0.4"), "temperature": D("17.0")},
    ]
    assert res["upcast"]["temperature"] == D("12.5")
    assert res["delta_temperature"] == D("-6.0")  # 12.5 - 18.5


def test_recheck_gap_strictly_over_limit_still_rejected():
    # 间隔严格超过上限仍不给温差
    down = SegmentSeries(
        ["0", "1"], ["0", "10"],
        ["0.1", "0.4"], ["20.0", "17.0"],
    )
    up = SegmentSeries(
        ["10", "11"], ["10", "0"],
        ["10.5", "10.8"], ["15.0", "12.0"],
    )
    (res,) = recheck_job(down, up, ["2.5"], D("0"), D("0.29"))
    assert res["status"] == "no_delta"
    assert "超过允许的最大插值间隔" in res["reason"]


def test_recheck_query_out_of_range_still_no_delta():
    # 查询时刻真正超出温度记录范围仍不给温差
    down_p, down_t, up_p, up_t = _simple_profile()
    (res,) = _job(down_p, down_t, up_p, up_t, [0], lag=1.0, gap=2.0)
    assert res["status"] == "no_delta"
    assert "不外推" in res["reason"]


def test_recheck_empty_pressure_segment():
    down = SegmentSeries([], [], [(0, 1.0)], [1.0])
    up_p = [(10, 0), (11, 100)]
    up_t = [(10, 1.0), (11, 2.0)]
    up = SegmentSeries([t for t, _ in up_p], [p for _, p in up_p],
                       [t for t, _ in up_t], [v for _, v in up_t])
    (res,) = recheck_job(down, up, [50], 1.0, 2.0)
    assert res["status"] == "no_delta"
    assert "下放段无压力记录" in res["reason"]


def test_non_increasing_time_rejected():
    down = SegmentSeries([0, 0], [1, 2], [], [])
    up = SegmentSeries([0, 1], [1, 2], [], [])
    with pytest.raises(ValueError, match="严格递增"):
        recheck_job(down, up, [1], 0.0, 1.0)

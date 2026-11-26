"""CTD 下放/回收同压温差核对的核心算法。

业务背景: CTD 探头下放(downcast)与回收(upcast)经过同一压力时的温差是复标依据。

规则约定:
- 各段记录使用同一时钟, 时间戳(秒)在段内必须严格递增;
- 经过时刻按相邻压力点线性插值求得;
- 采样点恰好等于目标压力时, 同一采样点只算一次经过;
- 目标压力上的恒压停留(连续多个采样点等于目标压力)每个采样点各算一次,
  因此恒压停留必然构成"多次经过", 不给温差;
- 下放与回收各经过该压力恰好一次时, 才在各自经过时刻加上温度滞后秒数,
  用本段温度读数线性取值; 不跨超过上限的采样间隔, 不外推;
- 经过次数只由压力记录决定, 温度缺失不影响经过次数的统计;
- 批量核对不为每个压力重扫原始记录(见 find_crossings_batch)。
"""
from __future__ import annotations

import bisect
from dataclasses import dataclass

# 经过方式
KIND_LINEAR = "linear"  # 相邻压力点线性插值得到的经过
KIND_EXACT = "exact"    # 采样点恰好等于目标压力(只算一次)
KIND_DWELL = "dwell"    # 恒压停留中的采样点(每点算一次)

# 响应中最多列出的经过时刻个数, 防止恒压停留样本过多时报文过大
MAX_LISTED_CROSSING_TIMES = 50


@dataclass(frozen=True)
class Crossing:
    """一次经过目标压力的事件。"""

    time: float
    kind: str
    # 用到的压力记录 ((t, pressure), ...), linear 为 2 条, 其余为 1 条
    points: tuple


@dataclass
class SegmentSeries:
    """一段(下放或回收)的原始记录: 压力序列与温度序列, 同一时钟。"""

    pressure_times: list
    pressure_values: list
    temperature_times: list
    temperature_values: list

    def validate(self, name: str) -> None:
        _check_strictly_increasing(self.pressure_times, f"{name}.pressure")
        _check_strictly_increasing(self.temperature_times, f"{name}.temperature")

    @property
    def has_pressure(self) -> bool:
        return len(self.pressure_times) > 0


def _check_strictly_increasing(times, name: str) -> None:
    for i in range(1, len(times)):
        if times[i] <= times[i - 1]:
            raise ValueError(
                f"{name} 的时间戳必须严格递增, 第 {i} 个采样点违反: "
                f"{times[i - 1]} -> {times[i]}"
            )


def find_crossings_batch(times, pressures, targets):
    """一次扫描为所有待核压力求经过事件, 不为每个压力重扫原始记录。

    做法:
    1. 一趟扫描把恒值游程(连续相等采样点)按压力值分组, 只保留待核压力:
       孤立命中算 1 次经过, 恒压停留每个采样点算 1 次;
    2. 一趟扫描所有相邻区间, 对已排序的待核压力二分, 找出落入开区间
       (min(p_i, p_{i+1}), max(p_i, p_{i+1})) 的全部目标并线性插值经过时刻。

    返回 {目标压力: [Crossing, ...]}, 每个列表按经过时刻排序。
    """
    uniq = sorted(set(targets))
    events = {p: [] for p in uniq}
    n = len(times)

    # 1) 精确命中与恒压停留: 恒值游程分组
    i = 0
    while i < n:
        j = i
        while j + 1 < n and pressures[j + 1] == pressures[i]:
            j += 1
        value = pressures[i]
        if value in events:
            if j == i:
                # 孤立命中: 同一采样点只算一次
                events[value].append(
                    Crossing(times[i], KIND_EXACT, ((times[i], value),))
                )
            else:
                # 恒压停留: 每个采样点各算一次 -> 构成多次经过
                for k in range(i, j + 1):
                    events[value].append(
                        Crossing(times[k], KIND_DWELL, ((times[k], value),))
                    )
        i = j + 1

    # 2) 符号变化区间: 区间只扫一趟, 目标压力二分定位
    for i in range(n - 1):
        p0, p1 = pressures[i], pressures[i + 1]
        lo, hi = (p0, p1) if p0 < p1 else (p1, p0)
        if lo == hi:
            continue  # 恒值区间不产生插值经过, 停留已在游程中统计
        left = bisect.bisect_right(uniq, lo)   # 目标须严格大于 lo
        right = bisect.bisect_left(uniq, hi)   # 目标须严格小于 hi
        for k in range(left, right):
            target = uniq[k]
            frac = (target - p0) / (p1 - p0)
            tc = times[i] + frac * (times[i + 1] - times[i])
            events[target].append(
                Crossing(tc, KIND_LINEAR, ((times[i], p0), (times[i + 1], p1)))
            )

    for ev in events.values():
        ev.sort(key=lambda c: c.time)
    return events


def interpolate_temperature(times, temps, query_time, max_gap):
    """在 query_time 处用本段温度读数线性取值。

    返回 (value, points, error):
    - 成功: (温度值, 用到的 1~2 条 (t, temperature) 记录, None)
    - 失败: (None, [], 原因); 不跨超过 max_gap 的采样间隔, 不在记录范围外外推。
    """
    m = len(times)
    if m == 0:
        return None, [], "无温度记录"
    if query_time < times[0] or query_time > times[-1]:
        return None, [], (
            f"温度查询时刻 {query_time} 超出温度记录范围 "
            f"[{times[0]}, {times[-1]}], 不外推"
        )
    idx = bisect.bisect_left(times, query_time)
    if idx < m and times[idx] == query_time:
        return temps[idx], [(times[idx], temps[idx])], None
    lo, hi = idx - 1, idx
    gap = times[hi] - times[lo]
    if gap > max_gap:
        return None, [], (
            f"温度查询时刻 {query_time} 所在采样间隔 {gap}s "
            f"超过允许的最大插值间隔 {max_gap}s"
        )
    frac = (query_time - times[lo]) / gap
    value = temps[lo] + frac * (temps[hi] - temps[lo])
    return value, [(times[lo], temps[lo]), (times[hi], temps[hi])], None


def _segment_report(events, series: SegmentSeries, temp_lag, max_gap, label):
    """生成一个段在一个待核压力上的核对明细与问题列表。"""
    count = len(events)
    report = {
        "crossing_count": count,
        "crossing_times": [c.time for c in events[:MAX_LISTED_CROSSING_TIMES]],
        "crossing_times_truncated": count > MAX_LISTED_CROSSING_TIMES,
        "has_dwell_crossing": any(c.kind == KIND_DWELL for c in events),
    }
    problems = []
    if count == 0:
        if series.has_pressure:
            problems.append(f"{label}未经过该压力")
        else:
            problems.append(f"{label}无压力记录")
    elif count > 1:
        dwell_note = ", 含恒压停留" if report["has_dwell_crossing"] else ""
        problems.append(f"{label}多次经过该压力({count} 次{dwell_note})")
    else:
        crossing = events[0]
        report["crossing"] = {
            "time": crossing.time,
            "kind": crossing.kind,
            "pressure_points": [
                {"t": t, "pressure": p} for t, p in crossing.points
            ],
        }
        query_time = crossing.time + temp_lag
        report["temperature_query_time"] = query_time
        value, points, error = interpolate_temperature(
            series.temperature_times,
            series.temperature_values,
            query_time,
            max_gap,
        )
        if error is not None:
            # 一次经过缺温也照算经过次数: crossing_count 已给出, 只记温度问题
            report["temperature_error"] = error
            problems.append(f"{label}温度数据缺失: {error}")
        else:
            report["temperature"] = value
            report["temperature_points"] = [
                {"t": t, "temperature": v} for t, v in points
            ]
    return report, problems


def recheck_job(downcast: SegmentSeries, upcast: SegmentSeries,
                pressures, temp_lag, max_gap):
    """核对一次作业: 对每个待核压力给出回收减下放的温差或失败原因。"""
    downcast.validate("downcast")
    upcast.validate("upcast")

    # 待核压力去重并保持提交顺序
    ordered_targets = list(dict.fromkeys(pressures))

    down_events = find_crossings_batch(
        downcast.pressure_times, downcast.pressure_values, ordered_targets
    )
    up_events = find_crossings_batch(
        upcast.pressure_times, upcast.pressure_values, ordered_targets
    )

    results = []
    for target in ordered_targets:
        down_report, down_problems = _segment_report(
            down_events[target], downcast, temp_lag, max_gap, "下放段"
        )
        up_report, up_problems = _segment_report(
            up_events[target], upcast, temp_lag, max_gap, "回收段"
        )
        problems = down_problems + up_problems
        result = {
            "pressure": target,
            "downcast": down_report,
            "upcast": up_report,
        }
        if problems:
            result["status"] = "no_delta"
            result["delta_temperature"] = None
            result["reason"] = "; ".join(problems)
        else:
            # 回收减下放
            result["status"] = "ok"
            result["delta_temperature"] = (
                up_report["temperature"] - down_report["temperature"]
            )
            result["reason"] = None
        results.append(result)
    return results

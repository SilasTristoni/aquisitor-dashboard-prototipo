from __future__ import annotations

import math
import statistics
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings
from app.models.entities import (
    AlertEvent,
    Device,
    ElectricalSample,
    Measurement,
    MeasurementSession,
    SessionAnnotation,
    SessionChannelConfiguration,
    SessionDevice,
    TemperatureSample,
    User,
)
from app.schemas.contracts import PeriodReportRequest

settings = get_settings()


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _effective_timestamp(
    device_timestamp: datetime | None,
    received_timestamp: datetime,
    use_device_timestamp: bool,
) -> tuple[datetime, str]:
    if use_device_timestamp and device_timestamp is not None:
        return _utc(device_timestamp), "device"
    return _utc(received_timestamp), "received"


def _percentile(sorted_values: list[float], percentile: float) -> float | None:
    if not sorted_values:
        return None
    position = (len(sorted_values) - 1) * percentile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return sorted_values[lower]
    return sorted_values[lower] + (sorted_values[upper] - sorted_values[lower]) * (position - lower)


def _numeric_statistics(values: Iterable[float | None]) -> dict[str, float | int | None]:
    numbers = sorted(float(value) for value in values if value is not None and math.isfinite(value))
    if not numbers:
        return {
            "count": 0,
            "min": None,
            "max": None,
            "mean": None,
            "median": None,
            "standard_deviation": None,
            "range": None,
            "p05": None,
            "p95": None,
        }
    return {
        "count": len(numbers),
        "min": numbers[0],
        "max": numbers[-1],
        "mean": statistics.fmean(numbers),
        "median": statistics.median(numbers),
        "standard_deviation": statistics.pstdev(numbers) if len(numbers) > 1 else 0.0,
        "range": numbers[-1] - numbers[0],
        "p05": _percentile(numbers, 0.05),
        "p95": _percentile(numbers, 0.95),
    }


def _friendly_channel_name(channel: int, names: Iterable[str]) -> tuple[str | None, str]:
    generic = {
        f"t{channel}".casefold(),
        f"ch{channel}".casefold(),
        f"canal {channel}".casefold(),
        f"termopar {channel}".casefold(),
    }
    name = next(
        (
            candidate.strip()
            for candidate in sorted(names, key=lambda item: item.casefold())
            if candidate and candidate.strip().casefold() not in generic
        ),
        None,
    )
    return name, f"T{channel} — {name}" if name else f"T{channel}"


def _suggest_stabilization(temperatures: list[dict[str, Any]]) -> dict[str, Any]:
    """Return a transparent engineering suggestion; it never confirms the analysis window."""
    aggregate = []
    for point in sorted(temperatures, key=lambda item: item["timestamp"]):
        values = [value for value in point["channels"].values() if value is not None]
        if values:
            aggregate.append((point["timestamp"], statistics.fmean(values)))
    criteria = {
        "window_seconds": 180,
        "maximum_slope_c_per_minute": 0.2,
        "maximum_range_c": 1.0,
        "minimum_points": 5,
    }
    timestamps = [item[0] for item in aggregate]
    for index, (timestamp, _) in enumerate(aggregate):
        end = bisect_right(timestamps, timestamp + timedelta(seconds=180), lo=index)
        window = aggregate[index:end]
        if len(window) < criteria["minimum_points"]:
            continue
        elapsed_minutes = (window[-1][0] - window[0][0]).total_seconds() / 60
        if elapsed_minutes <= 0:
            continue
        values = [item[1] for item in window]
        slope = (values[-1] - values[0]) / elapsed_minutes
        if abs(slope) <= 0.2 and max(values) - min(values) <= 1.0:
            return {
                "suggested": True,
                "start": timestamp.isoformat(),
                "duration_seconds": max(0.0, (aggregate[-1][0] - timestamp).total_seconds()),
                "slope_c_per_minute": slope,
                "range_c": max(values) - min(values),
                "criteria": criteria,
                "requires_confirmation": True,
            }
    return {"suggested": False, "criteria": criteria, "requires_confirmation": True}


def _power_cycle_analysis(electrical: list[dict[str, Any]]) -> dict[str, Any] | None:
    values = [
        point["active_power_w"] for point in electrical if point["active_power_w"] is not None
    ]
    if len(values) < 3:
        return None
    low, high = min(values), max(values)
    if high - low < max(5.0, abs(high) * 0.2):
        return None
    threshold = low + (high - low) / 2
    on_seconds = off_seconds = 0.0
    on_values: list[float] = []
    cycle_durations: list[float] = []
    cycle_count = 0
    by_session: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for point in electrical:
        by_session[point["session_id"]].append(point)
    for points in by_session.values():
        ordered = sorted(points, key=lambda item: item["timestamp"])
        states = [
            point["active_power_w"] >= threshold if point["active_power_w"] is not None else None
            for point in ordered
        ]
        if states[0]:
            cycle_count += 1
        cycle_started = ordered[0]["timestamp"] if states[0] else None
        for previous, current, previous_on, current_on in zip(
            ordered, ordered[1:], states, states[1:], strict=False
        ):
            seconds = max(0.0, (current["timestamp"] - previous["timestamp"]).total_seconds())
            if (
                previous_on is None
                or current_on is None
                or seconds > settings.report_energy_max_gap_seconds
                or previous.get("acquisition_epoch") != current.get("acquisition_epoch")
            ):
                # A new observed segment cannot complete a cycle from before a gap.
                cycle_started = None
                if current_on:
                    cycle_count += 1
                continue
            if seconds <= settings.report_energy_max_gap_seconds:
                if previous_on:
                    on_seconds += seconds
                    on_values.append(previous["active_power_w"])
                else:
                    off_seconds += seconds
            if current_on and not previous_on:
                cycle_count += 1
                cycle_started = current["timestamp"]
            elif previous_on and not current_on and cycle_started is not None:
                cycle_durations.append((current["timestamp"] - cycle_started).total_seconds())
                cycle_started = None
    total = on_seconds + off_seconds
    return {
        "threshold_w": threshold,
        "cycle_count": cycle_count,
        "on_seconds": on_seconds,
        "off_seconds": off_seconds,
        "duty_cycle_percent": 100 * on_seconds / total if total else None,
        "mean_power_on_w": statistics.fmean(on_values) if on_values else None,
        "maximum_power_w": high,
        "mean_cycle_duration_seconds": statistics.fmean(cycle_durations)
        if cycle_durations
        else None,
        "method": "limiar central entre os níveis mínimo e máximo observados",
    }


def _integrate_energy_wh(
    points: list[dict[str, Any]], max_gap_seconds: float
) -> tuple[float, int, float]:
    ordered = sorted(points, key=lambda point: point["timestamp"])
    energy_wh = 0.0
    excluded_intervals = 0
    excluded_seconds = 0.0
    for previous, current in zip(ordered, ordered[1:], strict=False):
        interval = (current["timestamp"] - previous["timestamp"]).total_seconds()
        if interval <= 0:
            continue
        if (
            interval > max_gap_seconds
            or previous.get("active_power_w") is None
            or current.get("active_power_w") is None
            or previous.get("acquisition_epoch") != current.get("acquisition_epoch")
        ):
            excluded_intervals += 1
            excluded_seconds += interval
            continue
        average_power = (previous["active_power_w"] + current["active_power_w"]) / 2
        energy_wh += average_power * interval / 3600
    return energy_wh, excluded_intervals, excluded_seconds


def period_statistics(data: dict[str, Any]) -> dict[str, Any]:
    electrical = data["electrical"]
    temperatures = data["temperatures"]
    by_session_electrical: dict[int, list[dict[str, Any]]] = defaultdict(list)
    by_session_temperature: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for point in electrical:
        by_session_electrical[point["session_id"]].append(point)
    for point in temperatures:
        by_session_temperature[point["session_id"]].append(point)

    energy_wh = 0.0
    excluded_energy_intervals = 0
    excluded_energy_seconds = 0.0
    gaps = 0
    gap_seconds = 0.0
    observed_intervals: list[float] = []
    for points in by_session_electrical.values():
        session_energy, excluded, excluded_seconds = _integrate_energy_wh(
            points, settings.report_energy_max_gap_seconds
        )
        energy_wh += session_energy
        excluded_energy_intervals += excluded
        excluded_energy_seconds += excluded_seconds

    all_timestamps = [point["timestamp"] for point in electrical + temperatures]
    duration = (
        (max(all_timestamps) - min(all_timestamps)).total_seconds()
        if len(all_timestamps) > 1
        else 0.0
    )
    channel_values: dict[int, list[float]] = defaultdict(list)
    channel_available: Counter[int] = Counter()
    channel_expected: Counter[int] = Counter()
    channel_names: dict[int, set[str]] = defaultdict(set)
    per_session_channels: dict[tuple[int, int], list[float]] = defaultdict(list)
    timed_channel_values: dict[int, list[tuple[datetime, float]]] = defaultdict(list)
    critical_candidates: list[tuple[float, int, datetime]] = []
    maximum_delta: dict[str, Any] | None = None
    for point in temperatures:
        valid_at_timestamp: list[tuple[int, float]] = []
        for channel in data["selected_channels"]:
            channel_expected[channel] += 1
            value = point["channels"].get(channel)
            if (
                value is not None
                and math.isfinite(value)
                and point["quality"] not in {"invalid", "error", "bad"}
            ):
                channel_available[channel] += 1
                channel_values[channel].append(value)
                per_session_channels[(point["session_id"], channel)].append(value)
                timed_channel_values[channel].append((point["timestamp"], value))
                critical_candidates.append((value, channel, point["timestamp"]))
                valid_at_timestamp.append((channel, value))
            name = point["channel_names"].get(channel)
            if name:
                channel_names[channel].add(name)
        if len(valid_at_timestamp) >= 2:
            cold = min(valid_at_timestamp, key=lambda item: item[1])
            hot = max(valid_at_timestamp, key=lambda item: item[1])
            delta = hot[1] - cold[1]
            if maximum_delta is None or delta > maximum_delta["value_c"]:
                maximum_delta = {
                    "value_c": delta,
                    "hot_channel": hot[0],
                    "cold_channel": cold[0],
                    "timestamp": point["timestamp"].isoformat(),
                }

    channel_stats = []
    for channel in data["selected_channels"]:
        result = _numeric_statistics(channel_values[channel])
        friendly_name, label = _friendly_channel_name(channel, channel_names[channel])
        timed = sorted(timed_channel_values[channel])
        heating_rate = None
        if len(timed) > 1:
            elapsed_minutes = (timed[-1][0] - timed[0][0]).total_seconds() / 60
            if elapsed_minutes > 0:
                heating_rate = (timed[-1][1] - timed[0][1]) / elapsed_minutes
        result.update(
            {
                "peak": temperature_peak(data, [channel]),
                "channel": channel,
                "names": sorted(channel_names[channel]),
                "friendly_name": friendly_name,
                "label": label,
                "heating_rate_c_per_minute": heating_rate,
                "availability_percent": round(
                    100 * channel_available[channel] / channel_expected[channel], 2
                )
                if channel_expected[channel]
                else 0.0,
                "sessions": [
                    {
                        "session_id": session_id,
                        **_numeric_statistics(per_session_channels[(session_id, channel)]),
                    }
                    for session_id in sorted(
                        session_id
                        for session_id, candidate in per_session_channels
                        if candidate == channel
                    )
                ],
            }
        )
        channel_stats.append(result)

    populated_channel_stats = [item for item in channel_stats if item["count"]]
    critical = (
        min(critical_candidates, key=lambda item: (-item[0], item[2], item[1]))
        if critical_candidates
        else None
    )
    critical_channel = critical[1] if critical else None
    critical_names = channel_names[critical_channel] if critical_channel is not None else []
    _, critical_label = (
        _friendly_channel_name(critical_channel, critical_names)
        if critical_channel is not None
        else (None, None)
    )
    overall_temperature = _numeric_statistics(
        value for values in channel_values.values() for value in values
    )
    hottest_channel = (
        max(populated_channel_stats, key=lambda item: item["max"] or -math.inf)
        if populated_channel_stats
        else None
    )
    coldest_channel = (
        min(populated_channel_stats, key=lambda item: item["min"] or math.inf)
        if populated_channel_stats
        else None
    )
    greatest_variation = (
        max(populated_channel_stats, key=lambda item: item["range"] or 0.0)
        if populated_channel_stats
        else None
    )
    greatest_heating_rate = max(
        (item for item in populated_channel_stats if item["heating_rate_c_per_minute"] is not None),
        key=lambda item: item["heating_rate_c_per_minute"],
        default=None,
    )
    request = data["request"]
    source_quality = []
    for session in data["sessions"]:
        origin = max(_utc(datetime.fromisoformat(session["started_at"])), request.start)
        end = min(
            _utc(datetime.fromisoformat(session["ended_at"]))
            if session["ended_at"]
            else request.end,
            request.end,
        )
        for role, points in [("electrical", electrical), ("temperature", temperatures)]:
            devices = [d for d in session["devices"] if d.get("role") in {role, "combined"}]
            if not devices:
                continue
            stream = sorted(
                (p for p in points if p["session_id"] == session["id"]),
                key=lambda p: p["timestamp"],
            )
            cadence = next((d.get("cadence_ms") for d in devices if d.get("cadence_ms")), None)
            expected = (
                max(0, int((end - origin).total_seconds() * 1000 / cadence)) if cadence else None
            )
            delay = (stream[0]["timestamp"] - origin).total_seconds() if stream else None
            intervals = [
                (b["timestamp"] - a["timestamp"]).total_seconds()
                for a, b in zip(stream, stream[1:], strict=False)
            ]
            issue = not stream or (
                delay is not None and delay > max(request.sync_tolerance_ms / 1000, 2)
            )
            issue = issue or bool(expected and expected >= 10 and len(stream) < expected * 0.8)
            observed = statistics.median(intervals) if intervals else None
            frequency_reduced = bool(
                cadence and len(intervals) >= 4 and observed > cadence / 1000 * 1.5
            )
            reasons = []
            if not stream:
                reasons.append("no_samples")
            if frequency_reduced:
                reasons.append("reduced_frequency")
            if delay is not None and delay > max(request.sync_tolerance_ms / 1000, 2):
                reasons.append("late_start")
            if expected and expected >= 10 and len(stream) < expected * 0.8:
                reasons.append("missing_samples")
            limit = stream_gap_limit(
                stream, session, "thermal" if role == "temperature" else "electrical"
            )
            missing = [
                duration
                for duration, a, b in zip(intervals, stream, stream[1:], strict=False)
                if duration > limit or a.get("acquisition_epoch") != b.get("acquisition_epoch")
            ]
            gaps += len(missing)
            gap_seconds += sum(missing)
            observed_intervals.extend(intervals)
            ordered = sorted(intervals)
            trailing = (end - stream[-1]["timestamp"]).total_seconds() if stream else None
            duration = max(0, (end - origin).total_seconds())
            uncovered = duration if not stream else sum(missing) + (delay or 0) + (trailing or 0)
            valid = [
                p
                for p in stream
                if (
                    p.get("active_power_w") is not None
                    if role == "electrical"
                    else any(v is not None for v in p["channels"].values())
                )
            ]
            source_quality.append(
                {
                    "session_id": session["id"],
                    "role": role,
                    "count": len(stream),
                    "expected_count": expected,
                    "expected_interval_seconds": cadence / 1000 if cadence else None,
                    "frequency_reduced": frequency_reduced,
                    "reasons": reasons,
                    "first_delay_seconds": delay,
                    "observed_interval_seconds": observed,
                    "gap_count": len(missing),
                    "gap_seconds": sum(missing),
                    "largest_gap_seconds": max(missing, default=0),
                    "first_valid_at": valid[0]["timestamp"].isoformat() if valid else None,
                    "last_valid_at": valid[-1]["timestamp"].isoformat() if valid else None,
                    "first_at": stream[0]["timestamp"].isoformat() if stream else None,
                    "last_at": stream[-1]["timestamp"].isoformat() if stream else None,
                    "last_delay_seconds": trailing,
                    "coverage_fraction": max(0, 1 - uncovered / duration) if duration else None,
                    "mean_interval_seconds": statistics.mean(intervals) if intervals else None,
                    "max_interval_seconds": max(intervals, default=None),
                    "p95_interval_seconds": ordered[math.ceil(0.95 * len(ordered)) - 1]
                    if ordered
                    else None,
                    "p99_interval_seconds": ordered[math.ceil(0.99 * len(ordered)) - 1]
                    if ordered
                    else None,
                    "has_issue": issue or frequency_reduced or bool(missing),
                }
            )
    median_interval = statistics.median(observed_intervals) if observed_intervals else None
    analyzed_seconds = max(0.0, (request.end - request.start).total_seconds())
    full_session_seconds = sum(
        max(
            0.0,
            (
                (
                    _utc(datetime.fromisoformat(session["ended_at"]))
                    if session["ended_at"]
                    else request.end
                )
                - _utc(datetime.fromisoformat(session["started_at"]))
            ).total_seconds(),
        )
        for session in data["sessions"]
    )

    return {
        "general": {
            "source_quality": source_quality,
            "source_issue_count": sum(item["has_issue"] for item in source_quality),
            "session_count": len(data["sessions"]),
            "electrical_sample_count": len(electrical),
            "temperature_sample_count": len(temperatures),
            "alert_count": len(data["alerts"]),
            "coverage_start": min(all_timestamps).isoformat() if all_timestamps else None,
            "coverage_end": max(all_timestamps).isoformat() if all_timestamps else None,
            "coverage_seconds": duration,
            "analyzed_period_seconds": analyzed_seconds,
            "full_session_duration_seconds": full_session_seconds,
            "observed_frequency_hz": 1 / median_interval if median_interval else None,
            "gap_count": gaps,
            "gap_seconds": gap_seconds,
            "timestamp_fallback_count": data["timestamp_fallback_count"],
            "quality_counts": dict(
                Counter(point["quality"] for point in electrical + temperatures)
            ),
        },
        "electrical": {
            "peak": next(
                (
                    {
                        "value_w": point["active_power_w"],
                        "timestamp": point["timestamp"].isoformat(),
                        "elapsed_seconds": (
                            point["timestamp"]
                            - _utc(
                                datetime.fromisoformat(
                                    next(
                                        s["started_at"]
                                        for s in data["sessions"]
                                        if s["id"] == point["session_id"]
                                    )
                                )
                            )
                        ).total_seconds(),
                    }
                    for point in sorted(
                        (p for p in electrical if p["active_power_w"] is not None),
                        key=lambda p: p["active_power_w"],
                        reverse=True,
                    )
                ),
                None,
            ),
            "active_power_w": _numeric_statistics(point["active_power_w"] for point in electrical),
            "voltage_v": _numeric_statistics(point["voltage_v"] for point in electrical),
            "current_a": _numeric_statistics(point["current_a"] for point in electrical),
            "apparent_power_va": _numeric_statistics(
                point["apparent_power_va"] for point in electrical
            ),
            "reactive_power_var": _numeric_statistics(
                point["reactive_power_var"] for point in electrical
            ),
            "power_factor": _numeric_statistics(point["power_factor"] for point in electrical),
            "voltage_frequency_hz": _numeric_statistics(
                point["voltage_frequency_hz"] for point in electrical
            ),
            "current_frequency_hz": _numeric_statistics(
                point["current_frequency_hz"] for point in electrical
            ),
            "energy_wh": energy_wh
            if any(point["active_power_w"] is not None for point in electrical)
            else None,
            "energy_gap_limit_seconds": settings.report_energy_max_gap_seconds,
            "excluded_energy_intervals": excluded_energy_intervals,
            "excluded_energy_seconds": excluded_energy_seconds,
            "cycles": _power_cycle_analysis(electrical),
        },
        "channels": channel_stats,
        "temperature": {
            "peak": temperature_peak(data, data["selected_channels"]),
            **overall_temperature,
            "critical_channel": critical_channel,
            "critical_channel_label": critical_label,
            "critical_value_c": critical[0] if critical else None,
            "critical_timestamp": critical[2].isoformat() if critical else None,
            "hottest_channel": hottest_channel["channel"] if hottest_channel else None,
            "coldest_channel": coldest_channel["channel"] if coldest_channel else None,
            "greatest_variation_channel": greatest_variation["channel"]
            if greatest_variation
            else None,
            "maximum_delta_t": maximum_delta,
            "greatest_heating_rate": {
                "channel": greatest_heating_rate["channel"],
                "value_c_per_minute": greatest_heating_rate["heating_rate_c_per_minute"],
            }
            if greatest_heating_rate
            else None,
            "stabilization": _suggest_stabilization(temperatures),
        },
    }


def stream_gap_limit(points, session, source):
    role = "temperature" if source == "thermal" else "electrical"
    cadence = next(
        (
            d.get("cadence_ms")
            for d in session["devices"]
            if d.get("role") in {role, "combined"} and d.get("cadence_ms")
        ),
        None,
    )
    intervals = [
        (b["timestamp"] - a["timestamp"]).total_seconds()
        for a, b in zip(points, points[1:], strict=False)
        if b["timestamp"] > a["timestamp"]
    ]
    observed = statistics.median(intervals) if intervals else None
    # A slower, valid source is not an interruption. Never infer DUT state from a gap.
    interval = cadence / 1000 if cadence else observed or 0
    if source == "thermal" and any(
        d.get("protocol") == "wh_xl32_modbus" for d in session["devices"]
    ):
        interval = max(1.3, interval)
    return max(2 * interval, 0.1) if interval else settings.report_energy_max_gap_seconds


def missing_value_gaps(points, keys, source):
    gaps = []
    for key in keys:
        previous = None
        missing = False
        for point in points:
            value = point.get(key)
            if value is None or not math.isfinite(value):
                missing = True
            else:
                if missing and previous is not None:
                    gaps.append(
                        {
                            "source": source,
                            "after": previous.isoformat(),
                            "before": point["timestamp"].isoformat(),
                            "keys": [key],
                        }
                    )
                previous, missing = point["timestamp"], False
    return gaps


def temperature_peak(data: dict[str, Any], channels: list[int]) -> dict[str, Any] | None:
    """First real occurrence, before downsampling; ties use channel then session id."""
    candidates = [
        (point, channel, value)
        for point in data["temperatures"]
        for channel, value in point["channels"].items()
        if channel in channels
        and value is not None
        and math.isfinite(value)
        and point["quality"] not in {"invalid", "error", "bad"}
    ]
    if not candidates:
        return None
    point, channel, value = min(
        candidates,
        key=lambda item: (-item[2], item[0]["timestamp"], item[1], item[0]["session_id"]),
    )
    origin = next(s["started_at"] for s in data["sessions"] if s["id"] == point["session_id"])
    _, label = _friendly_channel_name(channel, [point["channel_names"].get(channel, "")])
    return {
        "value_c": value,
        "channel": channel,
        "label": label,
        "session_id": point["session_id"],
        "timestamp": point["timestamp"].isoformat(),
        "session_elapsed_seconds": (
            point["timestamp"] - _utc(datetime.fromisoformat(origin))
        ).total_seconds(),
        "period_elapsed_seconds": (point["timestamp"] - data["request"].start).total_seconds(),
        "tie_rule": "first_occurrence",
    }


def downsample_time_buckets(
    points: list[dict[str, Any]], value_keys: list[str], max_points: int
) -> list[dict[str, Any]]:
    """Reduce a single session/stream while retaining extrema and a bucket mean."""
    if len(points) <= max_points or max_points < 3:
        return points
    ordered = sorted(points, key=lambda point: point["timestamp"])
    start = ordered[0]["timestamp"].timestamp()
    end = ordered[-1]["timestamp"].timestamp()
    if end <= start:
        return ordered[:max_points]
    bucket_count = max(1, max_points // (2 * max(1, len(value_keys)) + 1))
    width = (end - start) / bucket_count
    buckets: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for point in ordered:
        index = min(bucket_count - 1, int((point["timestamp"].timestamp() - start) / width))
        buckets[index].append(point)

    selected: dict[tuple[datetime, int], dict[str, Any]] = {}
    for bucket in buckets.values():
        for key in value_keys:
            candidates = [point for point in bucket if point.get(key) is not None]
            if candidates:
                for point in (
                    min(candidates, key=lambda item: item[key]),
                    max(candidates, key=lambda item: item[key]),
                ):
                    selected[(point["timestamp"], id(point))] = point
        means = {
            key: statistics.fmean(values)
            for key in value_keys
            if (values := [point[key] for point in bucket if point.get(key) is not None])
        }
        if means:
            representative = dict(bucket[len(bucket) // 2])
            representative.update(means)
            selected[(representative["timestamp"], id(representative))] = representative
    selected[(ordered[0]["timestamp"], id(ordered[0]))] = ordered[0]
    selected[(ordered[-1]["timestamp"], id(ordered[-1]))] = ordered[-1]
    result = sorted(selected.values(), key=lambda point: point["timestamp"])
    if len(result) <= max_points:
        return result
    protected = {0, len(result) - 1}
    for key in value_keys:
        candidates = [
            (index, point) for index, point in enumerate(result) if point.get(key) is not None
        ]
        if candidates:
            protected.add(min(candidates, key=lambda item: item[1][key])[0])
            protected.add(max(candidates, key=lambda item: item[1][key])[0])
    remaining = max_points - len(protected)
    if remaining > 0:
        candidates = [index for index in range(len(result)) if index not in protected]
        step = len(candidates) / remaining
        protected.update(
            candidates[min(len(candidates) - 1, int(i * step))] for i in range(remaining)
        )
    return [result[index] for index in sorted(protected)[:max_points]]


def with_elapsed_seconds(points: list[dict[str, Any]], origin: datetime) -> list[dict[str, Any]]:
    """Add elapsed time from the session start without changing source timestamps."""
    if not points:
        return []
    return [
        {
            **point,
            "elapsed_seconds": (point["timestamp"] - origin).total_seconds(),
        }
        for point in points
    ]


class PeriodReportDataService:
    def __init__(self, db: Session):
        self.db = db

    def collect(self, request: PeriodReportRequest) -> dict[str, Any]:
        if (request.end - request.start).total_seconds() > settings.max_report_period_days * 86400:
            raise ValueError(
                f"O período máximo permitido é de {settings.max_report_period_days} dias"
            )
        sessions = self._sessions(request)
        if not sessions:
            raise ValueError("Nenhuma sessão foi encontrada no período e filtros informados")
        session_ids = [session.id for session in sessions]
        device_ids_by_session = self._session_devices(session_ids, sessions)
        allowed_session_ids = {
            session_id
            for session_id, device_ids in device_ids_by_session.items()
            if not request.device_ids or set(device_ids) & set(request.device_ids)
        }
        sessions = [session for session in sessions if session.id in allowed_session_ids]
        if not sessions:
            raise ValueError("Nenhuma sessão corresponde aos equipamentos selecionados")
        session_ids = [session.id for session in sessions]
        snapshots = self._channel_snapshots(session_ids)
        selected_channels = (
            request.channels
            if request.channels is not None
            else sorted({channel for (_, channel), config in snapshots.items() if config.enabled})
        )
        if not selected_channels and request.channels is None:
            selected_channels = list(range(1, 33))

        electrical, electrical_sessions = self._electrical(request, session_ids)
        temperatures, temperature_sessions = self._temperatures(
            request, session_ids, snapshots, selected_channels
        )
        electrical, temperatures = self._legacy_fallback(
            request,
            sessions,
            electrical,
            temperatures,
            electrical_sessions,
            temperature_sessions,
            snapshots,
            selected_channels,
        )
        session_starts = {session.id: _utc(session.started_at) for session in sessions}
        if not request.include_power and not request.include_electrical_details:
            electrical = []
        if not request.include_temperatures:
            temperatures = []
            selected_channels = []
        session_ends = {
            session.id: _utc(session.ended_at) if session.ended_at else request.end
            for session in sessions
        }
        electrical = [
            point
            for point in electrical
            if session_starts[point["session_id"]]
            <= point["timestamp"]
            <= session_ends[point["session_id"]]
        ]
        temperatures = [
            point
            for point in temperatures
            if session_starts[point["session_id"]]
            <= point["timestamp"]
            <= session_ends[point["session_id"]]
        ]
        if not request.include_open_channels:
            active_channels = sorted(
                {
                    channel
                    for point in temperatures
                    for channel, value in point["channels"].items()
                    if value is not None
                }
            )
            selected_channels = [
                channel for channel in selected_channels if channel in active_channels
            ]
            for point in temperatures:
                point["channels"] = {
                    channel: value
                    for channel, value in point["channels"].items()
                    if channel in selected_channels
                }
                point["channel_names"] = {
                    channel: name
                    for channel, name in point["channel_names"].items()
                    if channel in selected_channels
                }
        selected_electrical = request.include_power or request.include_electrical_details
        has_temperature_values = any(
            value is not None for point in temperatures for value in point["channels"].values()
        )
        if not (
            (selected_electrical and electrical)
            or (
                request.include_temperatures
                and (has_temperature_values or (request.include_open_channels and temperatures))
            )
        ):
            raise ValueError("Não existem medições no período e filtros informados")
        alerts = self._alerts(request, session_ids)
        fallback_count = sum(
            1 for point in electrical + temperatures if point["timestamp_source"] == "received"
        )
        session_rows = self._session_rows(sessions, device_ids_by_session, electrical, temperatures)
        data = {
            "annotations": [
                {
                    "session_id": row.session_id,
                    "timestamp": _utc(row.timestamp).isoformat(),
                    "title": row.title,
                    "description": row.description,
                    "kind": row.kind,
                }
                for row in self.db.scalars(
                    select(SessionAnnotation)
                    .where(
                        SessionAnnotation.session_id.in_(session_ids),
                        SessionAnnotation.timestamp >= request.start,
                        SessionAnnotation.timestamp <= request.end,
                    )
                    .order_by(SessionAnnotation.timestamp, SessionAnnotation.id)
                )
            ],
            "request": request,
            "sessions": session_rows,
            "electrical": electrical,
            "temperatures": temperatures,
            "alerts": alerts,
            "selected_channels": selected_channels,
            "timestamp_fallback_count": fallback_count,
        }
        from app.services.recovery_continuity import mark_recovery_epochs

        mark_recovery_epochs(self.db, session_ids, electrical, temperatures)
        data["statistics"] = period_statistics(data)
        from app.services.source_availability import collect_availability

        data["availability"] = collect_availability(
            self.db, session_ids, request.start, request.end
        )
        from app.services.company_identity import identity_data

        data["company_identity"] = identity_data(self.db)
        data["table_rows"] = self._table_rows(data, request.table_max_rows)
        return data

    def preview(self, request: PeriodReportRequest) -> dict[str, Any]:
        return self.preview_data(self.collect(request), request)

    def preview_data(self, data: dict[str, Any], request: PeriodReportRequest) -> dict[str, Any]:
        session_count = max(1, len(data["sessions"]))
        per_stream_limit = max(50, settings.report_preview_max_points // session_count)
        series = []
        for session in data["sessions"]:
            session_id = session["id"]
            session_start = datetime.fromisoformat(session["started_at"])
            electrical = [
                point for point in data["electrical"] if point["session_id"] == session_id
            ]
            temperatures = [
                point for point in data["temperatures"] if point["session_id"] == session_id
            ]
            temperature_keys = [f"channel_{channel}" for channel in data["selected_channels"]]
            flat_temperatures = [
                {
                    **point,
                    **{
                        f"channel_{channel}": point["channels"].get(channel)
                        for channel in data["selected_channels"]
                    },
                }
                for point in temperatures
            ]
            reduced_electrical = with_elapsed_seconds(
                downsample_time_buckets(electrical, ["active_power_w"], per_stream_limit),
                session_start,
            )
            # Keep actual boundary samples even when the preview is downsampled.
            # These are existing measurements, never the visual zero reference.
            for interval in data.get("availability", []):
                if interval["session_id"] != session_id:
                    continue
                left = datetime.fromisoformat(interval["start"])
                right = datetime.fromisoformat(interval["end"] or interval["confirmed_until"])
                before = next((p for p in reversed(electrical) if p["timestamp"] <= left), None)
                after = next((p for p in electrical if p["timestamp"] == right), None)
                for point in (before, after):
                    if point is not None and not any(
                        p["timestamp"] == point["timestamp"] for p in reduced_electrical
                    ):
                        reduced_electrical.extend(with_elapsed_seconds([point], session_start))
            reduced_electrical.sort(key=lambda point: point["timestamp"])
            reduced_temperatures = with_elapsed_seconds(
                downsample_time_buckets(flat_temperatures, temperature_keys, per_stream_limit),
                session_start,
            )
            gap_limits = {
                source: stream_gap_limit(points, session, source)
                for source, points in [("electrical", electrical), ("thermal", temperatures)]
            }
            series.append(
                {
                    "session_id": session_id,
                    "session_name": session["name"],
                    "session_started_at": session["started_at"],
                    "availability": [
                        {key: value for key, value in item.items() if key != "session_id"}
                        for item in data.get("availability", [])
                        if item["session_id"] == session_id
                    ]
                    if request.include_power
                    else [],
                    "gaps": [
                        {
                            "source": source,
                            "after": a["timestamp"].isoformat(),
                            "before": b["timestamp"].isoformat(),
                        }
                        for source, points in [
                            ("electrical", electrical),
                            ("thermal", temperatures),
                        ]
                        for a, b in zip(points, points[1:], strict=False)
                        if (b["timestamp"] - a["timestamp"]).total_seconds() > gap_limits[source]
                        or a.get("acquisition_epoch") != b.get("acquisition_epoch")
                    ]
                    + missing_value_gaps(electrical, ["active_power_w"], "electrical")
                    + missing_value_gaps(flat_temperatures, temperature_keys, "thermal"),
                    "electrical": self._serialize_points(reduced_electrical)
                    if request.include_power or request.include_electrical_details
                    else [],
                    "temperatures": self._serialize_points(reduced_temperatures)
                    if request.include_temperatures
                    else [],
                }
            )
        return {
            "period": {
                "start": request.start.isoformat(),
                "end": request.end.isoformat(),
                "timezone": request.timezone,
                "time_axis_mode": request.time_axis_mode,
            },
            "sessions": data["sessions"],
            "annotations": data["annotations"],
            "statistics": data["statistics"],
            "alerts": data["alerts"] if request.include_alerts else [],
            "selected_channels": data["selected_channels"],
            "channel_labels": {
                str(item["channel"]): item["label"] for item in data["statistics"]["channels"]
            },
            "series": series,
            "warnings": self._warnings(data),
        }

    def _sessions(self, request: PeriodReportRequest) -> list[MeasurementSession]:
        statement = (
            select(MeasurementSession)
            .where(
                MeasurementSession.started_at < request.end,
                or_(
                    MeasurementSession.ended_at.is_(None),
                    MeasurementSession.ended_at >= request.start,
                ),
            )
            .order_by(MeasurementSession.started_at, MeasurementSession.id)
        )
        if request.session_ids:
            statement = statement.where(MeasurementSession.id.in_(request.session_ids))
        return list(self.db.scalars(statement))

    def _session_devices(
        self, session_ids: list[int], sessions: list[MeasurementSession]
    ) -> dict[int, list[int]]:
        result: dict[int, list[int]] = defaultdict(list)
        for session_id, device_id in self.db.execute(
            select(SessionDevice.session_id, SessionDevice.device_id).where(
                SessionDevice.session_id.in_(session_ids)
            )
        ):
            result[session_id].append(device_id)
        for session in sessions:
            if not result[session.id]:
                result[session.id].append(session.device_id)
        return result

    def _channel_snapshots(
        self, session_ids: list[int]
    ) -> dict[tuple[int, int], SessionChannelConfiguration]:
        rows = self.db.scalars(
            select(SessionChannelConfiguration).where(
                SessionChannelConfiguration.session_id.in_(session_ids)
            )
        )
        return {(row.session_id, row.channel): row for row in rows}

    def _electrical(
        self, request: PeriodReportRequest, session_ids: list[int]
    ) -> tuple[list[dict[str, Any]], set[int]]:
        timestamp = (
            case(
                (ElectricalSample.source == "live", ElectricalSample.received_timestamp),
                else_=func.coalesce(
                    ElectricalSample.device_timestamp, ElectricalSample.received_timestamp
                ),
            )
            if request.use_device_timestamp
            else ElectricalSample.received_timestamp
        )
        statement = select(ElectricalSample).where(
            ElectricalSample.session_id.in_(session_ids),
            timestamp >= request.start,
            timestamp <= request.end,
        )
        if request.device_ids:
            statement = statement.where(ElectricalSample.device_id.in_(request.device_ids))
        rows = self.db.scalars(statement.order_by(ElectricalSample.session_id, timestamp)
                               .execution_options(yield_per=500))
        points = []
        for row in rows:
            effective, timestamp_source = _effective_timestamp(
                row.device_timestamp,
                row.received_timestamp,
                request.use_device_timestamp and row.source != "live",
            )
            points.append(
                {
                    "session_id": row.session_id,
                    "device_id": row.device_id,
                    "timestamp": effective,
                    "timestamp_source": timestamp_source,
                    "device_timestamp": _utc(row.device_timestamp)
                    if row.device_timestamp
                    else None,
                    "received_timestamp": _utc(row.received_timestamp),
                    "quality": row.quality,
                    "source": row.source,
                    "voltage_v": row.voltage_v,
                    "current_a": row.current_a,
                    "active_power_w": row.active_power_w,
                    "apparent_power_va": row.apparent_power_va,
                    "reactive_power_var": row.reactive_power_var,
                    "power_factor": row.power_factor,
                    "voltage_frequency_hz": row.voltage_frequency_hz,
                    "current_frequency_hz": row.current_frequency_hz,
                }
            )
        return points, {point["session_id"] for point in points}

    def _temperatures(
        self,
        request: PeriodReportRequest,
        session_ids: list[int],
        snapshots: dict[tuple[int, int], SessionChannelConfiguration],
        selected_channels: list[int],
    ) -> tuple[list[dict[str, Any]], set[int]]:
        timestamp = (
            case(
                (TemperatureSample.source == "live", TemperatureSample.received_timestamp),
                else_=func.coalesce(
                    TemperatureSample.device_timestamp, TemperatureSample.received_timestamp
                ),
            )
            if request.use_device_timestamp
            else TemperatureSample.received_timestamp
        )
        statement = (
            select(TemperatureSample)
            .options(selectinload(TemperatureSample.channels))
            .where(
                TemperatureSample.session_id.in_(session_ids),
                timestamp >= request.start,
                timestamp <= request.end,
            )
        )
        if request.device_ids:
            statement = statement.where(TemperatureSample.device_id.in_(request.device_ids))
        rows = self.db.scalars(statement.order_by(TemperatureSample.session_id, timestamp)
                               .execution_options(yield_per=256))
        points = []
        for row in rows:
            effective, timestamp_source = _effective_timestamp(
                row.device_timestamp,
                row.received_timestamp,
                request.use_device_timestamp and row.source != "live",
            )
            values = {
                item.channel: item.temperature_c
                if item.quality not in {"invalid", "error", "bad", "open"}
                and row.quality not in {"invalid", "error", "bad"}
                and item.temperature_c is not None
                and math.isfinite(item.temperature_c)
                else None
                for item in row.channels
                if item.channel in selected_channels
            }
            points.append(
                {
                    "session_id": row.session_id,
                    "device_id": row.device_id,
                    "timestamp": effective,
                    "timestamp_source": timestamp_source,
                    "device_timestamp": _utc(row.device_timestamp)
                    if row.device_timestamp
                    else None,
                    "received_timestamp": _utc(row.received_timestamp),
                    "quality": row.quality,
                    "source": row.source,
                    "ambient_temperature_c": row.ambient_temperature_c,
                    "channels": values,
                    "channel_names": {
                        channel: snapshots[(row.session_id, channel)].name
                        if (row.session_id, channel) in snapshots
                        else f"Termopar {channel}"
                        for channel in selected_channels
                    },
                }
            )
        return points, {point["session_id"] for point in points}

    def _legacy_fallback(
        self,
        request: PeriodReportRequest,
        sessions: list[MeasurementSession],
        electrical: list[dict[str, Any]],
        temperatures: list[dict[str, Any]],
        electrical_sessions: set[int],
        temperature_sessions: set[int],
        snapshots: dict[tuple[int, int], SessionChannelConfiguration],
        selected_channels: list[int],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        missing = {
            session.id
            for session in sessions
            if session.id not in electrical_sessions or session.id not in temperature_sessions
        }
        if not missing:
            return electrical, temperatures
        rows = list(
            self.db.scalars(
                select(Measurement)
                .options(selectinload(Measurement.temperatures))
                .where(
                    Measurement.session_id.in_(missing),
                    Measurement.timestamp >= request.start,
                    Measurement.timestamp <= request.end,
                )
                .order_by(Measurement.session_id, Measurement.timestamp)
            )
        )
        devices = {session.id: session.device_id for session in sessions}
        for row in rows:
            if request.device_ids and devices[row.session_id] not in request.device_ids:
                continue
            timestamp = _utc(row.timestamp)
            if row.session_id not in electrical_sessions:
                electrical.append(
                    {
                        "session_id": row.session_id,
                        "device_id": devices[row.session_id],
                        "timestamp": timestamp,
                        "timestamp_source": "legacy",
                        "quality": row.quality,
                        "source": "legacy",
                        "voltage_v": None,
                        "current_a": None,
                        "active_power_w": row.power_w,
                        "apparent_power_va": None,
                        "reactive_power_var": None,
                        "power_factor": None,
                        "voltage_frequency_hz": None,
                        "current_frequency_hz": None,
                    }
                )
            if row.session_id not in temperature_sessions and row.temperatures:
                values = {
                    item.channel: item.temperature_c
                    if item.quality not in {"invalid", "error", "bad", "open"}
                    and row.quality not in {"invalid", "error", "bad"}
                    and item.temperature_c is not None
                    and math.isfinite(item.temperature_c)
                    else None
                    for item in row.temperatures
                    if item.channel in selected_channels
                }
                temperatures.append(
                    {
                        "session_id": row.session_id,
                        "device_id": devices[row.session_id],
                        "timestamp": timestamp,
                        "timestamp_source": "legacy",
                        "quality": row.quality,
                        "source": "legacy",
                        "ambient_temperature_c": None,
                        "channels": values,
                        "channel_names": {
                            channel: snapshots[(row.session_id, channel)].name
                            if (row.session_id, channel) in snapshots
                            else f"Termopar {channel}"
                            for channel in selected_channels
                        },
                    }
                )
        electrical.sort(key=lambda point: (point["session_id"], point["timestamp"]))
        temperatures.sort(key=lambda point: (point["session_id"], point["timestamp"]))
        return electrical, temperatures

    def _alerts(self, request: PeriodReportRequest, session_ids: list[int]) -> list[dict[str, Any]]:
        if not request.include_alerts:
            return []
        rows = self.db.scalars(
            select(AlertEvent)
            .where(
                AlertEvent.session_id.in_(session_ids),
                AlertEvent.timestamp >= request.start,
                AlertEvent.timestamp <= request.end,
            )
            .order_by(AlertEvent.timestamp)
        )
        return [
            {
                "id": row.id,
                "session_id": row.session_id,
                "timestamp": _utc(row.timestamp).isoformat(),
                "metric": row.metric,
                "channel": row.channel,
                "measured_value": row.measured_value,
                "threshold": row.threshold,
                "severity": row.severity,
                "acknowledged": row.acknowledged,
            }
            for row in rows
        ]

    def _session_rows(
        self,
        sessions: list[MeasurementSession],
        device_ids_by_session: dict[int, list[int]],
        electrical: list[dict[str, Any]],
        temperatures: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        device_ids = sorted({item for values in device_ids_by_session.values() for item in values})
        devices = {
            row.id: row for row in self.db.scalars(select(Device).where(Device.id.in_(device_ids)))
        }
        roles_by_session: dict[int, dict[int, str]] = defaultdict(dict)
        for session_id, device_id, role in self.db.execute(
            select(SessionDevice.session_id, SessionDevice.device_id, SessionDevice.role).where(
                SessionDevice.session_id.in_([session.id for session in sessions])
            )
        ):
            roles_by_session[session_id][device_id] = role
        user_ids = sorted({session.user_id for session in sessions})
        users = {row.id: row for row in self.db.scalars(select(User).where(User.id.in_(user_ids)))}
        electrical_counts = Counter(point["session_id"] for point in electrical)
        temperature_counts = Counter(point["session_id"] for point in temperatures)
        return [
            {
                "id": session.id,
                "name": session.name,
                "started_at": _utc(session.started_at).isoformat(),
                "ended_at": _utc(session.ended_at).isoformat() if session.ended_at else None,
                "status": session.status,
                "analysis_period": {
                    "start": _utc(session.analysis_start).isoformat(),
                    "end": _utc(session.analysis_end).isoformat(),
                    "label": session.analysis_label,
                }
                if session.analysis_start
                else None,
                "operator": users[session.user_id].name if session.user_id in users else None,
                "metadata": dict(session.metadata_json or {}),
                "devices": [
                    {
                        "id": device_id,
                        "name": devices[device_id].name
                        if device_id in devices
                        else f"#{device_id}",
                        "protocol": devices[device_id].protocol if device_id in devices else None,
                        "role": roles_by_session[session.id].get(device_id, "combined"),
                        "manufacturer": devices[device_id].manufacturer
                        if device_id in devices
                        else None,
                        "model": devices[device_id].model if device_id in devices else None,
                        "serial_number": devices[device_id].serial_number
                        if device_id in devices
                        else None,
                        "port": devices[device_id].port if device_id in devices else None,
                        "baud_rate": devices[device_id].baud_rate if device_id in devices else None,
                        "cadence_ms": (session.metadata_json or {})
                        .get("source_cadence_ms", {})
                        .get(str(device_id))
                        or (
                            (devices[device_id].metadata_json or {}).get("expected_interval_ms")
                            if devices[device_id].protocol
                            not in {"wh_xl32_modbus", "gpm8213_serial"}
                            else None
                        )
                        or (
                            session.sample_interval_ms
                            if devices[device_id].protocol == "simulator"
                            else None
                        )
                        if device_id in devices
                        else None,
                    }
                    for device_id in device_ids_by_session[session.id]
                ],
                "electrical_samples": electrical_counts[session.id],
                "temperature_samples": temperature_counts[session.id],
            }
            for session in sessions
        ]

    def _table_rows(self, data: dict[str, Any], limit: int) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        rows: list[dict[str, Any]] = []
        tolerance = data["request"].sync_tolerance_ms / 1000
        for session in data["sessions"]:
            session_id = session["id"]
            electrical = sorted(
                (point for point in data["electrical"] if point["session_id"] == session_id),
                key=lambda point: point["timestamp"],
            )
            temperatures = sorted(
                (point for point in data["temperatures"] if point["session_id"] == session_id),
                key=lambda point: point["timestamp"],
            )
            electric_times = [point["timestamp"] for point in electrical]
            if temperatures:
                for temperature in temperatures:
                    nearest = None
                    index = bisect_left(electric_times, temperature["timestamp"])
                    candidates = electrical[max(0, index - 1) : index + 1]
                    if candidates:
                        candidate = min(
                            candidates,
                            key=lambda point: abs(
                                (point["timestamp"] - temperature["timestamp"]).total_seconds()
                            ),
                        )
                        if (
                            abs((candidate["timestamp"] - temperature["timestamp"]).total_seconds())
                            <= tolerance
                        ):
                            nearest = candidate
                    rows.append(
                        {
                            "session_id": session_id,
                            "timestamp": temperature["timestamp"].isoformat(),
                            "active_power_w": nearest["active_power_w"] if nearest else None,
                            "voltage_v": nearest["voltage_v"] if nearest else None,
                            "current_a": nearest["current_a"] if nearest else None,
                            "channels": temperature["channels"],
                        }
                    )
            else:
                rows.extend(
                    {
                        "session_id": session_id,
                        "timestamp": point["timestamp"].isoformat(),
                        "active_power_w": point["active_power_w"],
                        "voltage_v": point["voltage_v"],
                        "current_a": point["current_a"],
                        "channels": {},
                    }
                    for point in electrical
                )
        if len(rows) <= limit:
            return rows
        stride = len(rows) / limit
        return [rows[min(len(rows) - 1, int(index * stride))] for index in range(limit)]

    @staticmethod
    def _serialize_points(points: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                key: value.isoformat() if isinstance(value, datetime) else value
                for key, value in point.items()
                if key not in {"channel_names"}
            }
            for point in points
        ]

    @staticmethod
    def _warnings(data: dict[str, Any]) -> list[str]:
        warnings = []
        general = data["statistics"]["general"]
        electrical = data["statistics"]["electrical"]
        if general["gap_count"]:
            warnings.append(f"Foram detectadas {general['gap_count']} lacunas de aquisição.")
        for source in general.get("source_quality", []):
            if source["has_issue"]:
                role = "térmica" if source["role"] == "temperature" else "elétrica"
                warnings.append(
                    f"Sessão #{source['session_id']}: cobertura da fonte {role} incompleta "
                    f"({source['count']} leituras). Verifique o início e a cadência da aquisição."
                )
        if electrical["excluded_energy_intervals"]:
            warnings.append(
                "A integração de energia excluiu intervalos maiores que o limite de qualidade."
            )
        if len(data["sessions"]) > 1:
            warnings.append("As sessões são apresentadas como segmentos independentes.")
        return warnings

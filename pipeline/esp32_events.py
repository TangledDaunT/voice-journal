"""ESP32 events from dashboard SQLite: cigarette sensor rises, sleep, presence."""
import sqlite3
from collections import deque
from datetime import datetime, timedelta, timezone
from math import isfinite
from statistics import median

from .config import ESP_DB

IST = timezone(timedelta(hours=5, minutes=30))
CIG_CANDIDATE_PEAK = 55
CIG_CONFIRM_35_SECONDS = 90
CIG_CONFIRM_45_SECONDS = 30
CIG_AUC_THRESHOLD = 3000
CIG_AUC_BASELINE = 25
CIG_FILTERED_RISE = 60
CIG_END_DELTA = 20
CIG_END_SECONDS = 60
CIG_MAX_SECONDS = 15 * 60
CIG_REFRACTORY_SECONDS = 7 * 60
CIG_BASELINE_SECONDS = 120
CIG_MAX_SAMPLE_GAP_SECONDS = 90


def samples(start_ts, end_ts):
    con = sqlite3.connect(ESP_DB)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT * FROM samples WHERE ts BETWEEN ? AND ? ORDER BY ts",
            (start_ts, end_ts),
        ).fetchall()
    finally:
        con.close()
    return [dict(row) for row in rows]


def _filtered_value(row):
    try:
        value = float(row.get("mq_filtered"))
    except (TypeError, ValueError):
        return None
    return value if isfinite(value) else None


def _finish_event(event, end, reason):
    event["end"] = end
    event["duration_min"] = round((end - event["start"]) / 60, 1)
    event["end_reason"] = reason
    confidence = min(
        0.99,
        0.65
        + min(0.15, max(0, event["peak_delta"] - CIG_CANDIDATE_PEAK) / 200)
        + min(0.15, event["auc_above_25"] / 20000),
    )
    if CIG_CANDIDATE_PEAK <= event["peak_delta"] <= 65:
        confidence = min(confidence, 0.65)
    event["confidence"] = round(confidence, 2)
    return event


def _near_miss(candidate, reason, ts):
    return {
        "type": "cigarette_near_miss",
        "start": candidate["start"],
        "end": ts,
        "peak_delta": candidate["peak_delta"],
        "mq_filtered_rise": round(candidate["mq_filtered_rise"], 1),
        "auc_above_25": round(candidate["auc_above_25"], 1),
        "reason": reason,
        "start_iso": datetime.fromtimestamp(candidate["start"], IST).isoformat(),
        "end_iso": datetime.fromtimestamp(ts, IST).isoformat(),
    }


def _detect_cigarettes(rows):
    events = []
    near_misses = []
    baseline_values = deque()
    candidate = None
    last_ts = None
    refractory_until = 0

    def clear_candidate(reason, ts):
        nonlocal candidate
        if candidate is not None and candidate["confirmed"] is None:
            near_misses.append(_near_miss(candidate, reason, ts))
        candidate = None

    for row in sorted(rows, key=lambda item: item["ts"]):
        ts = float(row["ts"])
        delta = float(row.get("mq_delta") or 0)
        filtered = _filtered_value(row)

        while baseline_values and ts - baseline_values[0][0] > CIG_BASELINE_SECONDS:
            baseline_values.popleft()
        baseline = median(value for _, value in baseline_values) if baseline_values else None
        filtered_rise = (
            max(0.0, filtered - baseline)
            if filtered is not None and baseline is not None else 0.0
        )
        if filtered is not None:
            baseline_values.append((ts, filtered))

        if last_ts is not None and ts - last_ts > CIG_MAX_SAMPLE_GAP_SECONDS:
            if candidate is not None and candidate["confirmed"] is not None:
                event = dict(candidate)
                for key in ("last_ts", "last_delta", "below_20_since",
                            "above_35_since", "above_45_since"):
                    event.pop(key, None)
                event["confirmed_at"] = candidate["confirmed"]
                events.append(_finish_event(event, last_ts, "sample_gap"))
                candidate = None
                refractory_until = ts + CIG_REFRACTORY_SECONDS
            else:
                clear_candidate("sample_gap", last_ts)
        last_ts = ts

        if ts < refractory_until:
            continue

        if candidate is None:
            if delta < CIG_CANDIDATE_PEAK:
                continue
            candidate = {
                "type": "cigarette",
                "start": ts,
                "peak_delta": delta,
                "peak_mq": row.get("mq"),
                "peak_mq_filtered": filtered,
                "baseline_mq_filtered": baseline,
                "mq_filtered_rise": filtered_rise,
                "auc_above_25": 0.0,
                "above_35_since": ts if delta >= 35 else None,
                "above_45_since": ts if delta >= 45 else None,
                "last_ts": ts,
                "last_delta": delta,
                "below_20_since": ts if delta < CIG_END_DELTA else None,
                "confirmed": None,
            }
        else:
            elapsed = ts - candidate["last_ts"]
            candidate["auc_above_25"] += (
                max(0.0, candidate["last_delta"] - CIG_AUC_BASELINE) * elapsed
            )
            candidate["peak_delta"] = max(candidate["peak_delta"], delta)
            if row.get("mq") is not None:
                candidate["peak_mq"] = max(candidate["peak_mq"] or row["mq"], row["mq"])
            if filtered is not None:
                candidate["peak_mq_filtered"] = max(
                    candidate["peak_mq_filtered"] or filtered, filtered
                )
            rise_from_candidate = (
                max(0.0, filtered - candidate["baseline_mq_filtered"])
                if filtered is not None and candidate["baseline_mq_filtered"] is not None
                else 0.0
            )
            candidate["mq_filtered_rise"] = max(
                candidate["mq_filtered_rise"], rise_from_candidate
            )
            candidate["last_ts"] = ts
            candidate["last_delta"] = delta

            if delta >= 35:
                candidate["above_35_since"] = candidate["above_35_since"] or ts
            else:
                candidate["above_35_since"] = None
            if delta >= 45:
                candidate["above_45_since"] = candidate["above_45_since"] or ts
            else:
                candidate["above_45_since"] = None
            if delta < CIG_END_DELTA:
                candidate["below_20_since"] = candidate["below_20_since"] or ts
            else:
                candidate["below_20_since"] = None

        if candidate["confirmed"] is None:
            rule = None
            if (candidate["mq_filtered_rise"] >= CIG_FILTERED_RISE
                    and candidate["above_35_since"] is not None
                    and ts - candidate["above_35_since"] >= CIG_CONFIRM_35_SECONDS):
                rule = "delta_35_for_90s"
            elif (candidate["mq_filtered_rise"] >= CIG_FILTERED_RISE
                    and candidate["above_45_since"] is not None
                    and ts - candidate["above_45_since"] >= CIG_CONFIRM_45_SECONDS):
                rule = "delta_45_for_30s"
            elif (candidate["mq_filtered_rise"] >= CIG_FILTERED_RISE
                    and candidate["auc_above_25"] >= CIG_AUC_THRESHOLD):
                rule = "auc_above_25"
            if rule:
                candidate["confirmed"] = ts
                candidate["confirmation_rule"] = rule
        if candidate["confirmed"] is not None:
            if ts - candidate["start"] >= CIG_MAX_SECONDS:
                event = dict(candidate)
                event.pop("last_ts", None)
                event.pop("last_delta", None)
                event.pop("below_20_since", None)
                event.pop("above_35_since", None)
                event.pop("above_45_since", None)
                event["confirmed_at"] = candidate["confirmed"]
                events.append(_finish_event(
                    event, candidate["start"] + CIG_MAX_SECONDS, "duration_cap"
                ))
                candidate = None
                refractory_until = ts + CIG_REFRACTORY_SECONDS
            elif (candidate["below_20_since"] is not None
                  and ts - candidate["below_20_since"] >= CIG_END_SECONDS):
                event = dict(candidate)
                event.pop("last_ts", None)
                event.pop("last_delta", None)
                event.pop("below_20_since", None)
                event.pop("above_35_since", None)
                event.pop("above_45_since", None)
                event["confirmed_at"] = candidate["confirmed"]
                events.append(_finish_event(
                    event, candidate["below_20_since"], "delta_below_20_for_60s"
                ))
                candidate = None
                refractory_until = ts + CIG_REFRACTORY_SECONDS
        elif (candidate["below_20_since"] is not None
              and ts - candidate["below_20_since"] >= CIG_END_SECONDS):
            clear_candidate("not_confirmed", candidate["below_20_since"])

    if candidate is not None:
        if candidate["confirmed"] is None:
            clear_candidate("end_of_samples", candidate["last_ts"])
        else:
            event = dict(candidate)
            for key in ("last_ts", "last_delta", "below_20_since", "above_35_since", "above_45_since"):
                event.pop(key, None)
            event["confirmed_at"] = candidate["confirmed"]
            end = min(candidate["last_ts"], candidate["start"] + CIG_MAX_SECONDS)
            reason = (
                "duration_cap"
                if end >= candidate["start"] + CIG_MAX_SECONDS else "end_of_samples"
            )
            events.append(_finish_event(event, end, reason))

    for event in events:
        event["start_iso"] = datetime.fromtimestamp(event["start"], IST).isoformat()
        event["end_iso"] = datetime.fromtimestamp(event["end"], IST).isoformat()
        event["confirmed_iso"] = datetime.fromtimestamp(event["confirmed_at"], IST).isoformat()
        event["auc_above_25"] = round(event["auc_above_25"], 1)
        event["mq_filtered_rise"] = round(event["mq_filtered_rise"], 1)
    near_misses.sort(key=lambda item: item["start"])
    return events, near_misses


def cigarettes(rows):
    """Return confirmed cigarette events only; see events_for for near-miss audit."""
    return _detect_cigarettes(rows)[0]


def sleep_periods(rows, min_minutes=45):
    """Dark + no motion + sustained = likely sleep."""
    periods = []
    start = None
    for row in rows:
        quiet = (row["ch0"] or 0) <= 2 and not row["motion"]
        if quiet and start is None:
            start = row["ts"]
        if not quiet and start is not None:
            if row["ts"] - start >= min_minutes * 60:
                periods.append({
                    "type": "likely_sleep", "start": start, "end": row["ts"],
                    "start_iso": datetime.fromtimestamp(start, IST).isoformat(),
                    "end_iso": datetime.fromtimestamp(row["ts"], IST).isoformat(),
                })
            start = None
    if start is not None and rows and rows[-1]["ts"] - start >= min_minutes * 60:
        periods.append({
            "type": "likely_sleep", "start": start, "end": rows[-1]["ts"],
            "start_iso": datetime.fromtimestamp(start, IST).isoformat(),
            "end_iso": datetime.fromtimestamp(rows[-1]["ts"], IST).isoformat(),
        })
    return periods


def events_for(start_ts, end_ts):
    rows = samples(start_ts - CIG_BASELINE_SECONDS, end_ts)
    found, near_misses = _detect_cigarettes(rows)
    found = [event for event in found if start_ts <= event["start"] <= end_ts]
    near_misses = [
        event for event in near_misses if start_ts <= event["start"] <= end_ts
    ]
    day_rows = [row for row in rows if row["ts"] >= start_ts]
    return {
        "cigarettes": found,
        "cigarette_near_misses": near_misses,
        "sleep": sleep_periods(day_rows),
        "samples": len(day_rows),
    }

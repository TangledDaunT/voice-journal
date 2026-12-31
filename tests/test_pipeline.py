from pipeline.esp32_events import cigarettes,sleep_periods
from pipeline.recorder import in_window,chunk_seconds
from pipeline.esp32_events import samples as load_samples
from datetime import datetime,timezone,timedelta
import sqlite3
IST=timezone(timedelta(hours=5,minutes=30))
def test_window():
    assert in_window(datetime(2026,12,30,14,0,tzinfo=IST))
    assert in_window(datetime(2026,12,30,2,0,tzinfo=IST))
    assert not in_window(datetime(2026,12,30,8,0,tzinfo=IST))
def test_last_recording_chunk_stops_at_three():
    assert chunk_seconds(datetime(2026,12,30,2,59,30,tzinfo=IST))==30
    assert chunk_seconds(datetime(2026,12,30,13,0,tzinfo=IST))==3600
def _cigarette_rows(start, signal, end=200):
    rows = [
        {"ts": start + offset, "mq_delta": 0, "mq": 400,
         "mq_filtered": 400}
        for offset in range(-120, 0, 10)
    ]
    rows.extend(
        {"ts": start + offset, "mq_delta": signal(offset), "mq": 400 + signal(offset),
         "mq_filtered": 470 if signal(offset) else 400}
        for offset in range(0, end + 1, 10)
    )
    return rows


def test_cigarette_detector_requires_filtered_rise_two_stage_confirm_and_recovery():
    from pipeline.esp32_events import _detect_cigarettes

    start = datetime(2026, 12, 30, 17, 30, tzinfo=IST).timestamp()
    rows = _cigarette_rows(start, lambda t: 60 if t == 0 else 40 if t <= 90 else 0)
    found, near_misses = _detect_cigarettes(rows)

    assert len(found) == 1
    assert found[0]["start"] == start
    assert found[0]["confirmation_rule"] == "delta_35_for_90s"
    assert found[0]["mq_filtered_rise"] == 70
    assert found[0]["end_reason"] == "delta_below_20_for_60s"
    assert found[0]["end"] == start + 100
    assert near_misses == []


def test_cigarette_detector_uses_auc_and_logs_near_misses_without_counting():
    from pipeline.esp32_events import _detect_cigarettes

    start = datetime(2026, 12, 30, 17, 30, tzinfo=IST).timestamp()
    auc_rows = _cigarette_rows(
        start, lambda t: 55 if t == 0 else 50 if (t % 40) < 20 and t <= 500 else 30,
        end=640,
    )
    found, near_misses = _detect_cigarettes(auc_rows)
    assert len(found) == 1
    assert found[0]["confirmation_rule"] == "auc_above_25"
    assert found[0]["auc_above_25"] >= 3000
    assert found[0]["confidence"] == 0.65
    assert near_misses == []

    spike_rows = _cigarette_rows(start, lambda t: 60 if t == 0 else 0, end=80)
    found, near_misses = _detect_cigarettes(spike_rows)
    assert found == []
    assert len(near_misses) == 1
    assert near_misses[0]["reason"] == "not_confirmed"
    assert near_misses[0]["peak_delta"] == 60


def test_cigarette_confidence_cap_ends_above_peak_65():
    from pipeline.esp32_events import _finish_event

    event = {
        "start": 0,
        "peak_delta": 65,
        "auc_above_25": 20_000,
    }
    assert _finish_event(event, 60, "test")["confidence"] == 0.65

    event["peak_delta"] = 66
    assert _finish_event(event, 60, "test")["confidence"] > 0.65


def test_cigarette_detector_requires_filtered_rise_and_caps_duration():
    from pipeline.esp32_events import _detect_cigarettes

    start = datetime(2026, 12, 30, 17, 30, tzinfo=IST).timestamp()
    unfiltered_rows = _cigarette_rows(
        start, lambda t: 60 if t == 0 else 50 if t <= 90 else 0
    )
    for row in unfiltered_rows:
        if row["ts"] >= start:
            row["mq_filtered"] = 405
    found, near_misses = _detect_cigarettes(unfiltered_rows)
    assert found == []
    assert len(near_misses) == 1
    assert near_misses[0]["reason"] == "not_confirmed"

    capped_rows = _cigarette_rows(
        start, lambda t: 60 if t == 0 else 50, end=920
    )
    found, _ = _detect_cigarettes(capped_rows)
    assert len(found) == 1
    assert found[0]["end"] == start + 900
    assert found[0]["end_reason"] == "duration_cap"


def test_cigarette_detector_reads_samples_from_temporary_database(tmp_path, monkeypatch):
    database = tmp_path / "esp32.sqlite"
    connection = sqlite3.connect(database)
    connection.execute(
        "CREATE TABLE samples (ts REAL, mq_delta REAL, mq REAL, mq_filtered REAL)"
    )
    connection.executemany(
        "INSERT INTO samples VALUES (?, ?, ?, ?)",
        [(1, 45, 445, 400), (2, 60, 460, 470), (3, 50, 450, 470)],
    )
    connection.commit()
    connection.close()
    monkeypatch.setattr("pipeline.esp32_events.ESP_DB", database)

    assert [row["mq_delta"] for row in load_samples(1, 3)] == [45, 60, 50]


def test_events_for_logs_near_misses_but_counts_only_confirmed_events(
        tmp_path, monkeypatch):
    from pipeline.esp32_events import events_for

    database = tmp_path / "esp32.sqlite"
    connection = sqlite3.connect(database)
    connection.execute(
        "CREATE TABLE samples (ts REAL, mq_delta REAL, mq REAL, "
        "mq_filtered REAL, ch0 REAL, motion INTEGER)"
    )
    start = datetime(2026, 12, 30, 17, 30, tzinfo=IST).timestamp()
    rows = []
    for offset in range(-120, 901, 10):
        delta = 60 if offset in (0, 300) else 40 if 310 <= offset <= 390 else 0
        filtered = 470 if delta else 400
        rows.append((start + offset, delta, 400 + delta, filtered, 10, 0))
    connection.executemany("INSERT INTO samples VALUES (?,?,?,?,?,?)", rows)
    connection.commit()
    connection.close()
    monkeypatch.setattr("pipeline.esp32_events.ESP_DB", database)

    result = events_for(start - 120, start + 900)

    assert len(result["cigarettes"]) == 1
    assert result["cigarettes"][0]["start"] == start + 300
    assert len(result["cigarette_near_misses"]) == 1
    assert result["cigarette_near_misses"][0]["reason"] == "not_confirmed"


def test_cigarette_detector_replays_december_30_golden_day_when_sensor_db_exists():
    import pytest
    from pathlib import Path
    from pipeline.esp32_events import ESP_DB, events_for

    if not Path(ESP_DB).is_file():
        pytest.skip("local ESP32 database is not available")
    start = datetime(2026, 12, 30, 0, 0, tzinfo=IST).timestamp()
    end = datetime(2026, 12, 31, 0, 0, tzinfo=IST).timestamp()
    result = events_for(start, end)
    event_times = [
        datetime.fromtimestamp(event["start"], IST).strftime("%H:%M")
        for event in result["cigarettes"]
    ]

    # 2026-12-31 merged-plateau fix also recovers the strong evening
    # rises at 20:20, 21:36 and 22:43 (peak delta 159/175/443) that
    # the old filtered-rise gate rejected.
    assert event_times == [
        "03:26", "09:42", "15:01", "16:23", "17:38", "18:22",
        "20:20", "21:36", "22:43",
    ]
    near_miss_times = {
        datetime.fromtimestamp(event["start"], IST).strftime("%H:%M")
        for event in result["cigarette_near_misses"]
    }
    assert {"19:00", "19:42"} <= near_miss_times
    assert not {"19:00", "19:42"}.intersection(event_times)


def test_sleep():
    rows=[{"ts":i*60,"mq_delta":0,"mq":2500,"ch0":0,"motion":0} for i in range(120)]
    assert len(sleep_periods(rows))==1

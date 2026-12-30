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
def test_cigarette_detector_uses_rolling_mean_and_lower_confidence_near_threshold():
    start = datetime(2026, 12, 30, 17, 30, tzinfo=IST).timestamp()
    rows = [
        {"ts": start + offset, "mq_delta": delta, "mq": 400 + delta}
        for offset, delta in (
            [(t, (44, 60, 48, 62, 47, 58)[(t // 10) % 6])
             for t in range(0, 121, 10)]
            + [(t, 0) for t in range(130, 251, 10)]
        )
    ]

    assert cigarettes([row for row in rows if row["ts"] <= start + 160]) == []
    events = cigarettes(rows)

    assert len(events) == 1
    assert events[0]["peak_delta"] == 62
    assert events[0]["confidence"] < 0.7


def test_cigarette_detector_requires_sustained_mean_peak_and_recovery():
    start = datetime(2026, 12, 30, 17, 30, tzinfo=IST).timestamp()
    short_burst = [
        {"ts": start + t, "mq_delta": 60 if t in (0, 10) else 0,
         "mq": 460 if t in (0, 10) else 400}
        for t in range(0, 181, 10)
    ]
    rows = [{"ts": start + t, "mq_delta": 0, "mq": 400}
            for t in range(0, 1001, 10)]
    rows[2] = {"ts": start + 20, "mq_delta": 62, "mq": 462}
    for t in range(300, 401, 10):
        rows[t // 10] = {"ts": start + t, "mq_delta": 50, "mq": 450}

    assert cigarettes(short_burst) == []
    assert cigarettes(rows) == []


def test_cigarette_detector_reads_samples_from_temporary_database(tmp_path, monkeypatch):
    database = tmp_path / "esp32.sqlite"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE samples (ts REAL, mq_delta REAL, mq REAL)")
    connection.executemany(
        "INSERT INTO samples VALUES (?, ?, ?)",
        [(1, 45, 445), (2, 60, 460), (3, 50, 450)],
    )
    connection.commit()
    connection.close()
    monkeypatch.setattr("pipeline.esp32_events.ESP_DB", database)

    assert [row["mq_delta"] for row in load_samples(1, 3)] == [45, 60, 50]


def test_sleep():
    rows=[{"ts":i*60,"mq_delta":0,"mq":2500,"ch0":0,"motion":0} for i in range(120)]
    assert len(sleep_periods(rows))==1

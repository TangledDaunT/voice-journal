import http.client
import json
import threading
from http.server import ThreadingHTTPServer

from pipeline.analytics import weekly_report
from pipeline.colab_pipeline import remove_media_segments
from pipeline.dashboard import H, _speaker_aliases, display_speaker, format_ist
from pipeline.db import import_colab_result
from pipeline.media import classify_media_segment


def test_ist_format_and_speaker_labels():
    assert format_ist("2026-12-30T08:30:00Z") == "14:00:00 IST"
    assert display_speaker("Speaker ?") == "Unidentified speaker"
    assert display_speaker("Speaker 1") == "Main speaker"
    assert display_speaker("Speaker 11") == "Guest"
    assert display_speaker("Unknown", source_type="media") == "Background media excluded"


def test_speaker_aliases_select_two_regulars_and_keep_guests_distinct():
    report = {"speakers": [
        {"speaker": "Speaker 5", "regular_or_guest": "regular", "speaking_time_seconds": 500},
        {"speaker": "Speaker 6", "regular_or_guest": "regular", "speaking_time_seconds": 350},
        {"speaker": "Speaker 11", "regular_or_guest": "guest", "speaking_time_seconds": 200},
    ]}
    assert _speaker_aliases(report) == {
        "Speaker 5": "Main speaker 1",
        "Speaker 6": "Main speaker 2",
        "Speaker 11": "Guest 1",
    }


def test_unknown_antarctic_documentary_run_is_excluded_but_personal_speech_kept():
    lines = [
        {"start": 0, "end": 10, "speaker": "Unknown",
         "text": "Researchers describe the Antarctic ice sheet and glaciers near the polar mountain range."},
        {"start": 10, "end": 20, "speaker": "Unknown",
         "text": "The expedition studies mountains and ice shelves across Antarctica from a research station."},
        {"start": 25, "end": 30, "speaker": "Shreyansh",
         "text": "I want to visit the mountains with friends someday."},
    ]
    kept, audit = remove_media_segments(lines)
    assert [line["speaker"] for line in kept] == ["Shreyansh"]
    assert len(audit) == 2
    assert {line["reason"] for line in audit} == {"geographic documentary narration"}


def test_audio_byte_range_and_dashboard_status(tmp_path, monkeypatch):
    import pipeline.dashboard as dashboard
    import pipeline.db as db

    recording_root = tmp_path / "recordings"
    day_dir = recording_root / "2026-12-30"
    day_dir.mkdir(parents=True)
    recording = day_dir / "130000.wav"
    recording.write_bytes(b"0123456789")
    (day_dir / "130000.json").write_text(json.dumps({
        "start": "2026-12-30T13:00:00+05:30",
    }))
    monkeypatch.setattr(dashboard, "RECORDINGS", recording_root)
    monkeypatch.setattr(dashboard, "DATA", tmp_path / "data")
    monkeypatch.setattr(db, "DB", tmp_path / "journal.db")

    connection = db.init_db()
    connection.execute(
        "INSERT INTO days(date,summary,cigarette_count) VALUES(?,?,?)",
        ("2026-12-30", "old model summary", 2),
    )
    connection.execute(
        "INSERT INTO segments(date,start_ts,end_ts,speaker,text) VALUES(?,?,?,?,?)",
        ("2026-12-30", "2026-12-30T13:00:01+05:30",
         "2026-12-30T13:00:02+05:30", "Speaker ?", "actual conversation"),
    )
    connection.execute(
        "INSERT INTO media_audit(date,start_ts,end_ts,speaker,text,reason,confidence) "
        "VALUES(?,?,?,?,?,?,?)",
        ("2026-12-30", "2026-12-30T13:00:03+05:30",
         "2026-12-30T13:00:04+05:30", "Unknown", "Antarctica documentary",
         "documentary narration", 0.9),
    )
    connection.commit()

    server = ThreadingHTTPServer(("127.0.0.1", 0), H)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        item = dashboard.recording_items()[0]
        client = http.client.HTTPConnection(*server.server_address)
        client.request("GET", f"/audio/{item['id']}", headers={"Range": "bytes=2-5"})
        response = client.getresponse()
        assert response.status == 206
        assert response.getheader("Content-Range") == "bytes 2-5/10"
        assert response.read() == b"2345"

        client.request("GET", "/api/status?date=2026-12-30")
        status = json.loads(client.getresponse().read())
        assert status["day"]["cigarette_count"] == 2
        assert "Antarctica" not in status["summary"]["text"]
        assert status["segments"][0]["speaker"] == "Unidentified speaker"

        client.request("GET", "/")
        page = client.getresponse().read().decode()
        assert "Show excluded media" in page
        assert "Mean ASR confidence" in page
        assert "sensor rule score" in page
        assert "active" in page
        client.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_dashboard_status_survives_server_restart(tmp_path, monkeypatch):
    import pipeline.dashboard as dashboard
    import pipeline.db as db

    monkeypatch.setattr(db, "DB", tmp_path / "journal.db")
    monkeypatch.setattr(dashboard, "DATA", tmp_path / "data")
    monkeypatch.setattr(dashboard, "RECORDINGS", tmp_path / "recordings")
    connection = db.init_db()
    connection.execute(
        "INSERT INTO days(date,summary,cigarette_count) VALUES(?,?,?)",
        ("2026-12-30", "persistent after restart", 1),
    )
    connection.commit()

    for _ in range(2):
        server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = http.client.HTTPConnection(*server.server_address)
            client.request("GET", "/api/status?date=2026-12-30")
            response = client.getresponse()
            payload = json.loads(response.read())
            assert response.status == 200
            assert payload["day"]["cigarette_count"] == 1
            assert "Room-sensor events recorded 1 cigarette" in payload["summary"]["text"]
            client.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


def test_weekly_report_aggregates_stress_and_emotion(tmp_path, monkeypatch):
    import pipeline.db as db

    monkeypatch.setattr(db, "DB", tmp_path / "journal.db")
    connection = db.init_db()
    for day, score, distribution in (
        ("2026-12-29", 50, {"anxious": 2}),
        ("2026-12-30", 25, {"positive": 1}),
    ):
        connection.execute(
            "INSERT INTO speaker_daily(date,speaker,speaking_time_seconds,stress_level,"
            "emotion,speaking_style,segment_count,stress_score,stress_count,"
            "emotion_distribution,words_per_minute) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (day, "Shreyansh", 60, "moderate", "neutral", "conversational",
             2, score, 1, json.dumps(distribution), 100),
        )
    report = weekly_report(connection, "2026-12-30")["speakers"][0]
    assert report["stress_score"] == 38
    assert report["emotion_distribution"] == {"anxious": 2, "positive": 1}
    assert report["words_per_minute"] == 100


def test_sensor_events_ground_summary_and_filter_media(tmp_path, monkeypatch):
    import pipeline.db as db

    monkeypatch.setattr(db, "DB", tmp_path / "journal.db")
    result = tmp_path / "result.json"
    result.write_text(json.dumps({
        "date": "2026-12-30",
        "cigarette_count": 99,
        "segments": [
            {"start": 1, "end": 3, "speaker": "Unknown",
             "text": "Welcome back to my channel, Antarctica glacier adventure",
             "confidence": 0.73},
            {"start": 4, "end": 6, "speaker": "Shreyansh",
             "text": "Aaj ghar pe kya banana hai?", "confidence": 0.73}
        ],
        "model": {
            "transcription": "faster-whisper/large-v3 + Hindi adapter",
            "summarization": "Qwen/Qwen3-14B-AWQ",
        },
        "esp32": {"cigarettes": [
            {"start_iso": "2026-12-30T14:56:00+05:30",
             "peak_delta": 60, "duration_min": 1.0, "confidence": 0.82},
            {"start_iso": "2026-12-30T20:12:00+05:30"},
        ], "cigarette_near_misses": [
            {"start_iso": "2026-12-30T15:10:00+05:30", "peak_delta": 58,
             "reason": "not_confirmed"},
        ], "sleep": []},
    }))
    import_colab_result(result)
    connection = db.init_db()
    day = connection.execute(
        "SELECT summary,cigarette_count,transcription_model,summary_model "
        "FROM days WHERE date='2026-12-30'"
    ).fetchone()
    assert day["cigarette_count"] == 2
    assert day["transcription_model"] == "faster-whisper/large-v3 + Hindi adapter"
    assert day["summary_model"] == "Qwen/Qwen3-14B-AWQ"
    assert connection.execute(
        "SELECT COUNT(*) FROM events WHERE type='cigarette_near_miss'"
    ).fetchone()[0] == 1
    assert "Aaj ghar pe kya banana hai?" in day["summary"]
    assert "Antarctica" not in day["summary"]
    assert "14:56:00 IST" in day["summary"]
    assert "20:12:00 IST" in day["summary"]
    assert connection.execute("SELECT COUNT(*) FROM segments").fetchone()[0] == 1

    import pipeline.dashboard as dashboard
    monkeypatch.setattr(dashboard, "RECORDINGS", tmp_path / "recordings")
    monkeypatch.setattr(dashboard, "DATA", tmp_path / "data")
    status = dashboard.data("2026-12-30")
    assert status["day"]["asr_confidence"] == 0.73
    assert status["day"]["transcription_model"] == "faster-whisper/large-v3 + Hindi adapter"
    assert json.loads(status["events"][0]["detail"])["confidence"] == 0.82

    media = classify_media_segment({
        "text": "",
        "audio_features": {"music_probability": 0.96, "speech_probability": 0.02},
    })
    assert media["source_type"] == "media"


def test_cigarette_detector_uses_sustained_peak_clearup_and_refractory():
    from pipeline.esp32_events import cigarettes

    samples = []
    start = 1_798_650_000
    for offset in range(-120, 0, 10):
        samples.append({
            "ts": start + offset, "mq_delta": 0, "mq": 400, "mq_filtered": 400,
        })
    for offset in range(0, 1201, 10):
        delta = 80 if offset < 120 else 85 if 800 <= offset < 920 else 0
        if offset == 60:
            delta = 107
        samples.append({
            "ts": start + offset, "mq_delta": delta, "mq": 400 + delta,
            "mq_filtered": 400 + delta,
        })

    found = cigarettes(samples)
    assert len(found) == 2
    assert found[0]["peak_delta"] == 107
    assert found[1]["peak_delta"] == 85
    assert start + 800 <= found[1]["start"] <= start + 840

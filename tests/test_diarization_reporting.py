import json

from pipeline.analytics import analyze_speakers, weekly_report
from pipeline.colab_pipeline import remove_media_segments
from pipeline.db import import_colab_result, init_db
from pipeline.speakers import merge_cluster_ids


def test_cluster_merging_uses_similarity_small_cluster_and_cap():
    mapping = merge_cluster_ids(
        {
            1: [1.0, 0.0],
            2: [0.99, 0.01],
            3: [0.0, 1.0],
            4: [-1.0, 0.0],
        },
        {1: 20.0, 2: 1.0, 3: 10.0, 4: 5.0},
        threshold=0.9,
        min_cluster_seconds=2.0,
        max_speakers=2,
    )
    assert mapping == {1: 1, 2: 1, 3: 3, 4: None}


def test_media_filter_removes_explicit_context_and_audits_without_false_positive():
    lines = [
        {"start": 0, "end": 2, "speaker": "Speaker 1",
         "text": "Welcome back to my channel, like and subscribe"},
        {"start": 2, "end": 4, "speaker": "Shreyansh", "text": "The video is ready"},
    ]
    transcript, audit = remove_media_segments(lines)
    assert [line["text"] for line in transcript] == ["The video is ready"]
    assert audit[0]["reason"] == "channel introduction"
    assert audit[0]["confidence"] >= 0.9


def test_speaker_daily_metrics_merge_overlaps_and_weekly_guest_status():
    segments = [
        {"start": 1, "end": 4, "speaker": "Shreyansh", "text": "I am worried about this"},
        {"start": 3, "end": 5, "speaker": "Shreyansh", "text": "I feel stressed and upset"},
        {"start": 1, "end": 2, "speaker": "Guest", "text": "Great"},
    ]
    daily = analyze_speakers(segments, "2026-12-30")
    shreyansh = next(row for row in daily if row["speaker"] == "Shreyansh")
    assert shreyansh["speaking_time_seconds"] == 4.0
    assert shreyansh["stress_level"] == "high"
    assert shreyansh["emotion"] == "sad"


def test_colab_import_persists_metrics_media_audit_and_weekly_report(tmp_path, monkeypatch):
    import pipeline.db as db

    monkeypatch.setattr(db, "DB", tmp_path / "voice-journal.db")
    result = tmp_path / "result.json"
    result.write_text(json.dumps({
        "date": "2026-12-30",
        "segments": [
            {"start": 0, "end": 10, "speaker": "Speaker 1", "text": "Good morning everyone"},
            {"start": 5, "end": 15, "speaker": "Speaker 1", "text": "I feel worried"},
        ],
        "media_audit": [
            {"start": 15, "end": 20, "speaker": "Unknown", "text": "Game over",
             "reason": "game narration", "confidence": 0.95},
        ],
    }))
    assert import_colab_result(result) == "2026-12-30"
    connection = init_db()
    report = weekly_report(connection, "2026-12-30")
    assert report["speakers"][0]["speaking_time_seconds"] == 15.0
    assert report["speakers"][0]["regular_or_guest"] == "guest"
    assert connection.execute("SELECT COUNT(*) FROM media_audit").fetchone()[0] == 1

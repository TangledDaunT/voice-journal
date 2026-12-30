import json

from pipeline.analytics import analysis_speaker_labels, analyze_speakers, weekly_report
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


def test_media_filter_detects_sustained_narration_and_repeated_calls_to_action():
    lines = [
        {"start": 0, "end": 8, "speaker": "Speaker 11",
         "text": "For centuries, people have studied the origins of this remarkable civilization."},
        {"start": 8, "end": 16, "speaker": "Speaker 11",
         "text": "Researchers have found evidence hidden deep beneath the desert."},
        {"start": 16, "end": 22, "speaker": "Speaker 11",
         "text": "The story of this ancient city is only beginning to unfold."},
        {"start": 40, "end": 42, "speaker": "Speaker 11", "text": "Subscribe for more."},
        {"start": 42, "end": 44, "speaker": "Speaker 11", "text": "Please subscribe."},
        {"start": 30, "end": 33, "speaker": "Speaker 5",
         "text": "Aaj ghar pe kya banana hai?"},
        {"start": 33, "end": 38, "speaker": "Speaker 5",
         "text": "I think we should get some groceries today."},
        {"start": 38, "end": 42, "speaker": "Speaker 5",
         "text": "Mujhe lagta hai ghar pe sabzi hai."},
        {"start": 100, "end": 103, "speaker": "Speaker 5",
         "text": "Aaj mujhe ghar pe dinner banana hai."},
        {"start": 103, "end": 108, "speaker": "Speaker 5",
         "text": "Haan, main abhi kitchen mein hoon."},
        {"start": 130, "end": 139, "speaker": "Speaker 5",
         "text": "According to the latest research, the ancient city developed beside the river."},
        {"start": 139, "end": 148, "speaker": "Speaker 5",
         "text": "Its location protected trade routes and connected nearby communities for generations."},
        {"start": 148, "end": 157, "speaker": "Speaker 5",
         "text": "Today, archaeologists continue to study its streets, buildings, and records to understand how ordinary people lived."},
    ]

    kept, audit = remove_media_segments(lines)

    assert [segment["text"] for segment in kept] == [
        "Aaj ghar pe kya banana hai?",
        "I think we should get some groceries today.",
        "Mujhe lagta hai ghar pe sabzi hai.",
        "Aaj mujhe ghar pe dinner banana hai.",
        "Haan, main abhi kitchen mein hoon.",
    ]
    assert len(audit) == 8
    assert any(item["reason"] == "sustained documentary narration" for item in audit)
    assert any(item["reason"] == "repeated channel call-to-action" for item in audit)
    assert any(item["reason"] == "English narration after household language shift"
               for item in audit)


def test_media_filter_catches_hindi_and_historical_documentary_cues_only():
    lines = [
        {"start": "15:43:00", "end": "15:43:08", "speaker": "Shreyansh",
         "text": "घर पर आज क्या बनाना है?"},
        {"start": "15:50:54", "end": "15:51:04", "speaker": "Speaker 1",
         "text": "The whaling station stood on the opposite side of the island."},
        {"start": "15:51:32", "end": "15:51:37", "speaker": "Speaker 1",
         "text": "अंतार्टिका फाइनली प्रूव सब्सक्राइब"},
        {"start": "15:51:37", "end": "15:51:40", "speaker": "Speaker 1",
         "text": "सब्सक्राइब"},
        {"start": "15:51:53", "end": "15:51:56", "speaker": "Speaker 1",
         "text": "सब्सक्राइब"},
        {"start": "15:51:57", "end": "15:52:00", "speaker": "Speaker 1",
         "text": "सब्सक्राइब"},
        {"start": "15:53:00", "end": "15:53:08", "speaker": "Shreyansh",
         "text": "कल के लिए कुछ सामान लेना है।"},
        {"start": "15:55:12", "end": "15:55:23", "speaker": "Speaker 2",
         "text": "The Germans sailed toward Norway to hunt whales and produce oil."},
        {"start": "15:55:23", "end": "15:55:35", "speaker": "Speaker 2",
         "text": "Nazis in the Third Reich later used whale oil, while Hitler ordered ships across the sea."},
        {"start": "15:59:38", "end": "15:59:45", "speaker": "Speaker 1",
         "text": "यह सब्सक्राइब होता है"},
        {"start": "16:00:00", "end": "16:00:08", "speaker": "Shreyansh",
         "text": "आज घर में दाल और चावल हैं।"},
    ]

    kept, audit = remove_media_segments(lines)

    assert [segment["text"] for segment in kept] == [
        "घर पर आज क्या बनाना है?",
        "कल के लिए कुछ सामान लेना है।",
        "आज घर में दाल और चावल हैं।",
    ]
    assert len(audit) == 8
    assert any(item["reason"] == "whaling station documentary context" for item in audit)
    assert any(item["reason"] == "Hindi Antarctica reference" for item in audit)
    assert any(item["reason"] == "Hindi channel call-to-action" for item in audit)
    assert any(item["reason"] == "historical documentary narration" for item in audit)


def test_media_context_excludes_dinosaur_narration_across_speakers_and_keeps_hinglish():
    lines = [
        {"start": 0, "end": 8, "speaker": "Unknown",
         "text": "Dinosaurs roamed the earth millions of years ago, long before humans existed."},
        {"start": 8, "end": 16, "speaker": "Speaker 3",
         "text": "These powerful predators hunted across the ancient landscape."},
        {"start": 16, "end": 24, "speaker": "Speaker 4",
         "text": "Fossils show how each species evolved during the Jurassic period."},
        {"start": 25, "end": 30, "speaker": "Shreyansh",
         "text": "Aaj ghar pe kya banana hai?"},
        {"start": 31, "end": 37, "speaker": "Shivangi",
         "text": "Haan, dal aur chawal bana lete hain."},
        {"start": 40, "end": 45, "speaker": "Shreyansh",
         "text": "Aaj movie dekhna hai, dinner ke baad."},
        {"start": 50, "end": 56, "speaker": "Shreyansh",
         "text": ("I watched Jurassic Park again last night, it was fun and the "
                  "dinosaur scenes still look great.")},
        {"start": 56, "end": 62, "speaker": "Shivangi",
         "text": ("The dinosaurs and predators looked surprisingly believable, "
                  "especially in the forest chase sequence.")},
    ]

    kept, audit = remove_media_segments(lines)

    assert [segment["text"] for segment in kept] == [
        "Aaj ghar pe kya banana hai?",
        "Haan, dal aur chawal bana lete hain.",
        "Aaj movie dekhna hai, dinner ke baad.",
        ("I watched Jurassic Park again last night, it was fun and the "
         "dinosaur scenes still look great."),
        ("The dinosaurs and predators looked surprisingly believable, "
         "especially in the forest chase sequence."),
    ]
    assert len(audit) == 3
    assert {item["reason"] for item in audit} == {"documentary topic narration"}


def test_dinosaur_media_detection_keeps_context_across_long_segment_packs():
    lines = [
        {"start": index * 6, "end": index * 6 + 5, "speaker": "Unknown",
         "text": text}
        for index, text in enumerate([
            "They crossed the valley before sunrise each day.",
            "The landscape stretched toward the distant hills.",
            "Every season brought a new change to the region.",
            "The animals moved quietly through the open terrain.",
            "Their path continued beyond the edge of the forest.",
            "The climate shifted as the years passed.",
            "Dinosaurs roamed across the ancient earth in herds.",
            "Large predators hunted smaller animals for survival.",
            "Fossils reveal how species evolved over millions of years.",
            "The creatures vanished after a dramatic extinction.",
            "Paleontologists study bones uncovered in the rock.",
            "Tyrannosaurus tracked prey across the prehistoric plains.",
        ])
    ]

    kept, audit = remove_media_segments(lines)

    assert kept == []
    assert len(audit) == len(lines)
    assert {item["reason"] for item in audit} == {"documentary topic narration"}


def test_analysis_aliases_prioritize_two_regular_speakers():
    speakers = [
        {"speaker": "Speaker 5", "regular_or_guest": "regular",
         "speaking_time_seconds": 500},
        {"speaker": "Speaker 6", "regular_or_guest": "regular",
         "speaking_time_seconds": 350},
        {"speaker": "Speaker 11", "regular_or_guest": "guest",
         "speaking_time_seconds": 200},
        {"speaker": "Speaker 12", "regular_or_guest": "guest",
         "speaking_time_seconds": 100},
        {"speaker": "Unknown", "regular_or_guest": "guest",
         "speaking_time_seconds": 50},
    ]

    assert analysis_speaker_labels(speakers) == {
        "Speaker 5": "Speaker 1",
        "Speaker 6": "Speaker 2",
        "Speaker 11": "Speaker 3",
        "Speaker 12": "Speaker 4",
    }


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


def test_reimport_resolves_companion_speakers_filters_media_and_is_idempotent(
        tmp_path, monkeypatch):
    import pipeline.db as db

    monkeypatch.setattr(db, "DB", tmp_path / "voice-journal.db")
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    result = bundle / "result.json"
    result.write_text(json.dumps({
        "date": "2026-12-30",
        "segments": [
            {"start": 1, "end": 3, "speaker": "Speaker ?",
             "text": "I feel worried about finishing this work"},
            {"start": 4, "end": 6, "speaker": "Speaker ?",
             "text": "Welcome back to my channel, like and subscribe"},
            {"start": 7, "end": 8, "speaker": "Speaker ?", "text": "Unmatched speech"},
        ],
        "media_audit": [
            {"start": 4, "end": 6, "speaker": "Speaker ?", "text":
             "Welcome back to my channel, like and subscribe",
             "reason": "channel introduction", "confidence": 0.95},
        ],
    }))
    (bundle / "diarization.json").write_text(json.dumps({"turns": [
        {"start": 0, "end": 3.5, "speaker": "Speaker 1"},
        {"start": 3.5, "end": 6.5, "speaker": "Speaker 2"},
    ]}))
    (bundle / "manifest.json").write_text(json.dumps({"timestamp_map": [
        {"clean_start": 0, "clean_end": 10, "orig_start": 5,
         "source_start": "2026-12-30T13:00:00+05:30"},
    ]}))

    assert import_colab_result(result) == "2026-12-30"
    assert import_colab_result(result) == "2026-12-30"
    connection = init_db()
    segments = connection.execute(
        "SELECT start_ts,speaker,text FROM segments ORDER BY start_ts"
    ).fetchall()
    assert [row["speaker"] for row in segments] == ["Speaker 1", "Unknown"]
    assert segments[0]["start_ts"] == "2026-12-30T13:00:06+05:30"
    assert all("channel" not in row["text"] for row in segments)
    audit = connection.execute("SELECT speaker,text FROM media_audit").fetchall()
    assert len(audit) == 1
    assert audit[0]["speaker"] == "Speaker 2"
    assert connection.execute("SELECT COUNT(*) FROM speaker_daily").fetchone()[0] == 2
    assert connection.execute(
        "SELECT COUNT(*) FROM embeddings WHERE text LIKE '%channel%'"
    ).fetchone()[0] == 0
    report = weekly_report(connection, "2026-12-30")
    assert {row["speaker"] for row in report["speakers"]} == {"Speaker 1", "Unknown"}


def test_colab_import_caps_named_speakers_at_four_plus_unknown(tmp_path, monkeypatch):
    import pipeline.db as db

    monkeypatch.setattr(db, "DB", tmp_path / "voice-journal.db")
    result = tmp_path / "result.json"
    result.write_text(json.dumps({
        "date": "2026-12-30",
        "segments": [
            {"start": index, "end": index + 1, "speaker": f"Speaker {index}",
             "text": f"speech from speaker {index}"}
            for index in range(1, 6)
        ],
    }))

    import_colab_result(result)
    connection = init_db()
    speakers = {
        row[0] for row in connection.execute("SELECT DISTINCT speaker FROM segments")
    }
    assert speakers == {"Speaker 1", "Speaker 2", "Speaker 3", "Speaker 4", "Unknown"}


def test_alternating_speaker_antarctic_window_and_versioned_reclassification(
        tmp_path, monkeypatch):
    import pipeline.db as db

    monkeypatch.setattr(db, "DB", tmp_path / "voice-journal.db")
    connection = init_db()
    date = "2026-12-30"
    connection.execute(
        "INSERT INTO days(date,summary,llm_output) VALUES(?,?,?)",
        (date, "old mountain trip summary", "old hallucinated trip to the mountains"),
    )
    lines = [
        ("15:50:00", "15:50:10", "Shreyansh", "Aaj ghar pe kya banana hai?"),
        ("15:50:54", "15:51:04", "Speaker 1",
         "At the whaling station on the island, the captain watched the icy mountains."),
        ("15:51:04", "15:51:14", "Speaker 2",
         "The sailors crossed the glacial ridges during the expedition."),
        ("15:51:14", "15:51:17", "Speaker 1", "अंतार्टिका सब्सक्राइब"),
        ("15:51:17", "15:51:29", "Speaker 2",
         "Germans and Nazis reached South Georgia, where a glacier looked like an alien spacecraft."),
        ("15:51:29", "15:51:39", "Speaker 1",
         "Across the Weddell Sea, the ship continued its journey."),
    ]
    connection.executemany(
        "INSERT INTO segments(date,start_ts,end_ts,speaker,text,source) "
        "VALUES(?,?,?,?,?,'colab')",
        [(date, start, end, speaker, text) for start, end, speaker, text in lines],
    )
    connection.execute(
        "INSERT INTO speaker_daily(date,speaker,speaking_time_seconds,stress_level,"
        "emotion,speaking_style,segment_count) VALUES(?,?,?,?,?,?,?)",
        (date, "Speaker 2", 99, "high", "anxious", "detailed", 5),
    )
    media_text = lines[1][3]
    connection.executemany(
        "INSERT INTO media_audit(date,start_ts,end_ts,speaker,text,reason,confidence) "
        "VALUES(?,?,?,?,?,?,?)",
        [(date, lines[1][0], lines[1][1], lines[1][2], media_text,
          "old classifier", 0.8)] * 2,
    )
    connection.commit()

    connection = init_db()
    kept = connection.execute(
        "SELECT speaker,text FROM segments WHERE date=?", (date,)
    ).fetchall()
    assert [(row["speaker"], row["text"]) for row in kept] == [
        ("Shreyansh", "Aaj ghar pe kya banana hai?")
    ]
    audit = connection.execute(
        "SELECT COUNT(*) FROM media_audit WHERE date=?", (date,)
    ).fetchone()[0]
    assert audit == 5
    daily = connection.execute(
        "SELECT speaker,segment_count FROM speaker_daily WHERE date=?", (date,)
    ).fetchall()
    assert [(row["speaker"], row["segment_count"]) for row in daily] == [
        ("Shreyansh", 1)
    ]
    day = connection.execute(
        "SELECT summary,llm_output,summary_json,media_classifier_version "
        "FROM days WHERE date=?", (date,)
    ).fetchone()
    assert "Aaj ghar pe kya banana hai?" in day["summary"]
    assert "mountain" not in day["summary"].lower()
    assert day["llm_output"] == day["summary"]
    assert [citation["text"] for citation in json.loads(day["summary_json"])["citations"]] == [
        "Aaj ghar pe kya banana hai?"
    ]
    assert day["media_classifier_version"] == db._MEDIA_CLASSIFIER_VERSION

    init_db()
    assert connection.execute(
        "SELECT COUNT(*) FROM media_audit WHERE date=?", (date,)
    ).fetchone()[0] == 5

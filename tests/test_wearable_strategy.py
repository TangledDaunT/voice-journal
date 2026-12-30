def test_enrollment_enroll_identify_rename_and_status(tmp_path, monkeypatch):
    import pipeline.enrollment as enrollment

    monkeypatch.setattr(enrollment, "STORE", tmp_path / "enrollment.json")
    enrollment.enroll("Shreyansh", [3, 4], 50)
    assert enrollment.identify([0.6, 0.8]) == {
        "name": "Shreyansh", "similarity": 1.0,
    }
    status = {item["name"]: item for item in enrollment.enrollment_status()}
    assert status["Shreyansh"]["seconds"] == 50
    assert not status["Shreyansh"]["complete"]
    assert not status["Shivangi"]["enrolled"]
    enrollment.rename("Shreyansh", "Shrey")
    assert enrollment.identify([0.6, 0.8])["name"] == "Shrey"
    store = enrollment.load_enrollment()
    assert store["renames"][0]["old"] == "Shreyansh"
    assert store["renames"][0]["new"] == "Shrey"
    assert store["people"]["Shrey"]["embedding"] == [0.6, 0.8]


def test_speaker_prior_enrolled_two_speaker_guest_noise_and_duplicate_merge():
    from pipeline.speaker_prior import assign_clusters

    enrolled = [{"name": "Shreyansh", "embedding": [1, 0]}]
    assigned = assign_clusters(
        {"known": [1, 0], "ordinary": [0, 1], "small": [-1, 0]},
        {"known": 10, "ordinary": 25, "small": 7},
        enrolled,
    )
    assert assigned["known"]["name"] == "Shreyansh"
    assert assigned["known"]["kind"] == "enrolled"
    assert assigned["ordinary"]["speaker"] == "Speaker 2"
    assert assigned["ordinary"]["kind"] == "unknown"
    assert assigned["small"]["speaker"] == "Media/Noise"
    assert assigned["small"]["kind"] == "media_noise"

    guests = assign_clusters(
        {"first": [1, 0], "second": [-1, 0], "third": [0, 1]},
        {"first": 25, "second": 60, "third": 19},
        [],
    )
    assert guests["second"]["speaker"] == "Speaker 1"
    assert guests["first"]["speaker"] == "Speaker 2"
    assert guests["third"]["kind"] == "media_noise"
    extra_guest = assign_clusters(
        {"regular1": [1, 0], "regular2": [0, 1], "guest": [-1, -1]},
        {"regular1": 20, "regular2": 20, "guest": 60},
        [{"name": "Shreyansh", "embedding": [1, 0]},
         {"name": "Shivangi", "embedding": [0, 1]}],
    )
    assert extra_guest["guest"]["kind"] == "guest"
    assert extra_guest["guest"]["speaker"] == "Guest 1"

    merged = assign_clusters(
        {"one": [1.0, 0], "two": [0.99, 0.01]},
        {"one": 35, "two": 30},
        [],
    )
    assert merged["one"]["speaker"] == merged["two"]["speaker"] == "Speaker 1"


def test_media_gate_conservative_classification_and_split():
    from pipeline.media_gate import classify_audio_features, gate_segments_before_asr

    music = classify_audio_features({
        "music_probability": 0.97, "speech_probability": 0.02,
    })
    assert music["decision"] == "exclude"
    assert classify_audio_features({
        "music_probability": 0.99, "speech_probability": 0.02,
        "enrolled_speaker_similarity": 0.8,
    })["decision"] == "keep"
    assert classify_audio_features({
        "media_probability": 0.72, "speech_probability": 0.55,
    })["decision"] == "uncertain"
    segments = [
        {"start": 0, "end": 4, "audio_features": {
            "music_probability": 0.97, "speech_probability": 0.01,
        }},
        {"start": 4, "end": 8, "text": "Personal conversation"},
    ]
    kept, excluded = gate_segments_before_asr(segments)
    assert kept == [segments[1]]
    assert excluded[0]["stage"] == "pre_asr"
    assert excluded[0]["source_type"] == "media"


def test_asr_routing_indic_gate_and_hinglish_order():
    from pipeline.asr_routing import choose_asr_route

    default = choose_asr_route(env={})
    assert default[0]["name"] == "IndicConformer"
    assert default[0]["gated"] and not default[0]["enabled"]
    enabled = choose_asr_route(env={"VJ_ENABLE_INDIC_CONFORMER": "1"})
    assert enabled[0]["enabled"]
    hinglish = choose_asr_route(hinglish=True, env={})
    assert hinglish[0]["name"] == "Oriserve Hindi2Hinglish"
    assert hinglish[-1]["name"] == "Whisper large-v3"


def test_summary_tiers_choose_daily_and_weekly_models():
    from pipeline.colab_pipeline import (
        DAILY_SUMMARY_MODEL, SUMMARY_MODEL, WEEKLY_SUMMARY_MODEL,
        summary_model_for_tier,
    )

    assert SUMMARY_MODEL == DAILY_SUMMARY_MODEL == "Qwen/Qwen2.5-7B-Instruct"
    assert summary_model_for_tier("daily", env={}) == DAILY_SUMMARY_MODEL
    assert summary_model_for_tier("weekly", env={}) == WEEKLY_SUMMARY_MODEL
    assert summary_model_for_tier(
        "daily", env={"VJ_SUMMARY_MODEL": "custom/local"}
    ) == "custom/local"


def test_golden_metrics_perfect_known_errors_and_events():
    from pipeline.golden_metrics import (
        cigarette_metrics, evaluate_golden_set, media_precision_recall,
        speaker_error_rate, wer,
    )

    assert wer("Hello, voice journal!", "hello voice journal") == 0
    assert wer("a b c d", "a x c") == 0.5
    assert speaker_error_rate(
        [{"start": 0, "end": 5, "speaker": "A"},
         {"start": 5, "end": 10, "speaker": "B"}],
        [{"start": 0, "end": 5, "speaker": "Y"},
         {"start": 5, "end": 10, "speaker": "X"}],
    ) == 0
    assert speaker_error_rate(
        [{"start": 0, "end": 10, "speaker": "A"}],
        [{"start": 0, "end": 8, "speaker": "A"},
         {"start": 8, "end": 10, "speaker": "B"}],
    ) == 0.2
    assert media_precision_recall([True, False, True], [True, True, False]) == {
        "precision": 0.5, "recall": 0.5, "f1": 0.5,
    }
    assert cigarette_metrics(3, 2)["count_error"] == 1
    result = evaluate_golden_set([{
        "reference": {"text": "same words", "turns": [], "media": [True],
                      "cigarette_count": 1},
        "prediction": {"text": "same words", "turns": [], "media": [True],
                       "cigarette_count": 1},
    }])
    assert result["wer"] == 0
    assert result["media"]["f1"] == 1
    assert result["cigarettes"]["recall"] == 1


def test_dashboard_adds_wearable_data_keys(tmp_path, monkeypatch):
    import pipeline.dashboard as dashboard
    import pipeline.db as db
    import pipeline.enrollment as enrollment

    monkeypatch.setattr(db, "DB", tmp_path / "journal.db")
    monkeypatch.setattr(dashboard, "DATA", tmp_path / "data")
    monkeypatch.setattr(dashboard, "RECORDINGS", tmp_path / "recordings")
    monkeypatch.setattr(enrollment, "STORE", tmp_path / "enrollment.json")
    enrollment.enroll("Shreyansh", [1, 0], 45)
    connection = db.init_db()
    connection.execute(
        "INSERT INTO days(date,summary,media_classifier_version) VALUES(?,?,?)",
        ("2026-12-30", "Summary", 4),
    )
    connection.execute(
        "INSERT INTO speaker_daily(date,speaker,speaking_time_seconds,stress_level,"
        "emotion,speaking_style,segment_count) VALUES(?,?,?,?,?,?,?)",
        ("2026-12-30", "Shreyansh", 30, "low", "neutral", "conversation", 2),
    )
    connection.execute(
        "INSERT INTO media_audit(date,text,reason,confidence,stage) VALUES(?,?,?,?,?)",
        ("2026-12-30", "music", "music", 0.98, "pre_asr"),
    )
    connection.commit()
    result = dashboard.data("2026-12-30")
    assert result["enrollment"][0]["name"] == "Shreyansh"
    assert result["speaker_stats"][0]["share"] == 1
    assert result["media_excluded_count"] == 1
    assert result["media_excluded_by_stage"] == {"pre_asr": 1}
    assert result["metrics"] == {"status": "not_run"}

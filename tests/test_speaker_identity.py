import json
import types


def test_diarization_only_emits_unresolved_clusters_without_registry_writes(
        tmp_path, monkeypatch):
    import numpy as np
    import pipeline.diarize as diarize_module
    import pipeline.speakers as speakers

    registry = tmp_path / "speakers.json"
    original = json.dumps({"speakers": [{"id": "legacy"}]})
    registry.write_text(original)
    monkeypatch.setattr(speakers, "REGISTRY", registry)

    class Segment:
        start = 0.0
        end = 2.0
        speaker = 3

    class Result(list):
        def sort_by_start_time(self):
            return self

    class FakeDiarizer:
        def process(self, audio):
            return Result([Segment()])

    fake_audio = types.ModuleType("soundfile")
    fake_audio.read = lambda path: (np.ones(32_000, dtype=np.float32), 16_000)
    monkeypatch.setitem(__import__("sys").modules, "soundfile", fake_audio)
    monkeypatch.setattr(diarize_module, "_diarizer", lambda: FakeDiarizer())
    monkeypatch.setattr(
        diarize_module, "_embedding", lambda audio, sample_rate: np.array([1.0, 0.0])
    )

    result = diarize_module.diarize("audio.wav")

    assert result["turns"][0]["speaker"] == "Unknown"
    assert result["turns"][0]["cluster_id"] == "3"
    assert result["cluster_profiles"]["3"]["duration"] == 2.0
    assert "embedding" not in result["cluster_profiles"]["3"]
    assert registry.read_text() == original


def test_profiles_are_rebuilt_from_retained_audio_spans_only(monkeypatch):
    import numpy as np
    import pipeline.diarize as diarize_module

    fake_audio = types.ModuleType("soundfile")
    fake_audio.read = lambda path, dtype: (np.arange(100, dtype=np.float32), 10)
    monkeypatch.setitem(__import__("sys").modules, "soundfile", fake_audio)
    embedded = []
    monkeypatch.setattr(
        diarize_module, "_embedding",
        lambda audio, sample_rate: embedded.append(audio.copy()) or np.array([1.0, 0.0]),
    )

    profiles = diarize_module.profiles_after_media(
        [{"start": 2, "end": 4, "cluster_id": "kept"}],
        {
            "kept": {"audio_path": "clean.wav", "offset": 0},
            "excluded_media": {"audio_path": "clean.wav", "offset": 0},
        },
    )

    assert set(profiles) == {"kept"}
    assert profiles["kept"]["embedding"] == [1.0, 0.0]
    assert len(embedded) == 1
    assert embedded[0].tolist() == list(range(20, 40))


def test_identity_is_resolved_after_filter_with_calibrated_mains_and_guest_idempotence(
        tmp_path, monkeypatch):
    import pipeline.enrollment as enrollment
    import pipeline.speaker_prior as prior
    import pipeline.speakers as speakers

    monkeypatch.setattr(enrollment, "STORE", tmp_path / "enrollment.json")
    monkeypatch.setattr(speakers, "REGISTRY", tmp_path / "speakers.json")
    enrollment.enroll("Shreyansh", [1, 0], 90, "shreyansh.wav")
    enrollment.enroll("Shivangi", [0, 1], 90, "shivangi.wav")

    profiles = {
        "main": {"embedding": [1, 0]},
        "media": {"embedding": [0.7, 0.7]},
        "guest": {"embedding": [-1, 0]},
    }
    retained = [
        {"start": 0, "end": 25, "cluster_id": "main", "speaker": "Unknown"},
        {"start": 100, "end": 160, "cluster_id": "guest", "speaker": "Unknown"},
    ]
    assignments = prior.identify_after_media(
        retained, profiles, list(enrollment.load_enrollment()["people"].values()),
        "day-audio-hash",
    )
    assert assignments["main"]["speaker"] == "Shreyansh"
    assert assignments["guest"]["name"] == "Guest 1"
    assert "media" not in assignments
    assert [segment["speaker"] for segment in retained] == [
        "Shreyansh", "guest-001",
    ]

    prior.identify_after_media(
        retained, profiles, list(enrollment.load_enrollment()["people"].values()),
        "day-audio-hash",
    )
    registry = speakers.load()
    assert len(registry["speakers"]) == 1
    assert registry["speakers"][0]["samples"] == 1


def test_legacy_registry_quarantined_and_short_or_ambiguous_guests_not_added(
        tmp_path, monkeypatch):
    import pipeline.speakers as speakers

    registry = tmp_path / "speakers.json"
    registry.write_text(json.dumps({
        "speakers": [
            {"id": f"Speaker {index}", "embedding": [1.0, 0.0]}
            for index in range(49)
        ],
    }))
    monkeypatch.setattr(speakers, "REGISTRY", registry)

    assert speakers.load()["speakers"] == []
    quarantined = list(tmp_path.glob("speakers.json.quarantine-*"))
    assert len(quarantined) == 1
    assert len(json.loads(quarantined[0].read_text())["speakers"]) == 49
    assert speakers.match_or_add([1, 0], duration_seconds=59) is None

    first = speakers.match_or_add(
        [1, 0], duration_seconds=60, source_hash="source-one"
    )
    assert first[:2] == ("guest-001", "Guest 1")
    assert speakers.match_or_add(
        [1, 0], duration_seconds=60, source_hash="source-one"
    ) == first
    assert speakers.match_or_add(
        [0, 1], duration_seconds=60, source_hash="source-two"
    )[:2] == ("guest-002", "Guest 2")
    assert speakers.match_or_add(
        [2**-0.5, 2**-0.5], duration_seconds=60,
        source_hash="ambiguous",
    ) is None
    assert len(speakers.load()["speakers"]) == 2
    assert not list(tmp_path.glob("speakers.json.*.tmp"))


def test_main_identity_requires_both_calibrations_and_enrollment_is_idempotent(
        tmp_path, monkeypatch):
    import pipeline.enrollment as enrollment

    monkeypatch.setattr(enrollment, "STORE", tmp_path / "enrollment.json")
    enrollment.enroll("Shreyansh", [1, 0], 90, "shreyansh-calibration.wav")
    assert enrollment.identify_main([1, 0]) is None

    enrollment.enroll("Shivangi", [0, 1], 90, "shivangi-calibration.wav")
    assert enrollment.identify_main([1, 0])["name"] == "Shreyansh"
    assert enrollment.identify_main([2**-0.5, 2**-0.5]) is None
    enrollment.enroll("Shreyansh", [1, 0], 90, "shreyansh-calibration.wav")
    assert enrollment.load_enrollment()["people"]["Shreyansh"]["enrolled_seconds"] == 90

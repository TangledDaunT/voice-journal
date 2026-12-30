import json
import sys
import types

import pipeline.nightly as nightly


def test_package_builds_colab_inputs_and_global_timestamp_map(tmp_path, monkeypatch):
    date = "2026-12-30"
    recordings = tmp_path / "recordings"
    day = recordings / date
    next_day = recordings / "2026-12-31"
    day.mkdir(parents=True)
    next_day.mkdir(parents=True)
    chunks = [day / "130000.wav", day / "140000.wav", next_day / "020000.wav"]
    for chunk in chunks:
        chunk.touch()

    monkeypatch.setattr(nightly, "DATA", tmp_path / "data")
    monkeypatch.setattr(nightly, "RECORDINGS", recordings)
    monkeypatch.setattr(nightly, "events_for", lambda start, end: {"cigarettes": [], "sleep": []})

    def clean_file(chunk):
        clean_path = tmp_path / f"{chunk.stem}-clean.mp3"
        clean_path.touch()
        return {
            "cleaned": str(clean_path),
            "clean_seconds": 5.0,
            "segments": [{"clean_start": 0.0, "clean_end": 5.0,
                          "orig_start": 10.0, "orig_end": 15.0}],
        }

    clean_module = types.ModuleType("pipeline.clean")
    clean_module.clean_file = clean_file
    diarize_module = types.ModuleType("pipeline.diarize")
    diarize_module.diarize = lambda path: {
        "turns": [{"start": 1.0, "end": 2.0, "speaker": "Speaker 1", "name": "Speaker 1"}]
    }
    drive_module = types.ModuleType("pipeline.drive_upload")
    def upload_and_delete_raw(cleaned, raw=None):
        raise RuntimeError("Drive account is not verified")
    drive_module.upload_and_delete_raw = upload_and_delete_raw
    monkeypatch.setitem(sys.modules, "pipeline.clean", clean_module)
    monkeypatch.setitem(sys.modules, "pipeline.diarize", diarize_module)
    monkeypatch.setitem(sys.modules, "pipeline.drive_upload", drive_module)

    def fake_ffmpeg(args, **kwargs):
        (tmp_path / "data" / "colab-bundles" / date / "cleaned.mp3").write_bytes(b"mp3")

    monkeypatch.setattr(nightly.subprocess, "run", fake_ffmpeg)

    manifest = nightly.package(date)
    bundle = tmp_path / "data" / "colab-bundles" / date
    diarization = json.loads((bundle / "diarization.json").read_text())
    local_profiles = json.loads(
        (tmp_path / "data" / "speaker-clusters" / f"{date}.json").read_text()
    )

    assert (bundle / "cleaned.mp3").exists()
    assert (bundle / "esp32_events.json").exists()
    assert local_profiles == {}
    assert diarization["turns"][0]["speaker"] == "Unknown"
    assert "cluster_profiles" not in diarization
    assert manifest["timestamp_map"][2]["clean_start"] == 10.0
    assert manifest["chunks"][-1].endswith("020000.wav")
    assert diarization["turns"][2]["start"] == 11.0
    assert len(manifest["drive_errors"]) == 3
    assert all(chunk.exists() for chunk in chunks)
    assert "--manifest manifest.json" in manifest["colab_command"]

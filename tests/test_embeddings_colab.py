import json, sqlite3
import pytest
from pipeline.embeddings import embed, chunk_segments, store_embeddings, search
from pipeline.colab_pipeline import (
    _transcript_batches, map_recording_times, merge_speakers, parse_llm_output,
)
from pipeline.drive_upload import remote_ready

def test_hash_embedding_deterministic():
    a, b = embed("cigarette smoke room"), embed("cigarette smoke room")
    assert a == b and len(a) >= 100

def test_vector_search_roundtrip():
    c = sqlite3.connect(":memory:")
    segs = [{"start": 1, "end": 5, "speaker": "Speaker 1", "text": "fuse box fix karna hai gate khul gaya"},
            {"start": 6, "end": 9, "speaker": "Speaker 2", "text": "khana kha liya biryani achhi thi"}]
    assert store_embeddings(c, "2026-12-30", segs) == 2
    hits = search(c, "fuse box gate")
    assert hits and "fuse" in hits[0]["text"]

def test_merge_speakers_by_overlap():
    lines = [{"start": 0, "end": 10, "text": "hi"}, {"start": 20, "end": 30, "text": "yo"}]
    turns = [{"start": 0, "end": 12, "speaker": "Speaker 1", "name": "Shreyansh"},
             {"start": 18, "end": 32, "speaker": "Speaker 2", "name": None}]
    out = merge_speakers(lines, turns)
    assert out[0]["speaker"] == "Speaker 1"
    assert out[0]["speaker_name"] == "Shreyansh"
    assert out[1]["speaker"] == "Speaker 2"

def test_merge_speakers_does_not_assign_identity_without_overlap():
    lines = [{"start": 10, "end": 12, "text": "unmatched"}]
    turns = [{"start": 0, "end": 2, "speaker": "Speaker 1", "name": "Shreyansh"}]
    assert merge_speakers(lines, turns)[0]["speaker"] == "Speaker ?"

def test_transcript_batches_keep_all_segments_with_bounded_payloads():
    lines = [{"start": i, "end": i + 1, "speaker": "Speaker 1", "text": "x" * 20}
             for i in range(8)]
    batches = _transcript_batches(lines, max_chars=100)
    assert len(batches) > 1
    assert [item["start"] for batch in batches for item in batch] == list(range(8))
    assert all(sum(len(json.dumps(item)) for item in batch) <= 100 for batch in batches)

def test_llm_output_must_be_valid_structured_result():
    result = {"summary": "ok", "llm_output": "details", "cigarette_count": 0,
              "sleep_start": None, "sleep_end": None, "events": [],
              "corrected_segments": []}
    assert parse_llm_output(json.dumps(result)) == result
    try:
        parse_llm_output("not json")
    except ValueError as exc:
        assert "invalid structured JSON" in str(exc)
    else:
        raise AssertionError("invalid LLM output must fail explicitly")

def test_llm_output_rejects_non_string_summaries_and_non_object_events():
    result = {"summary": 42, "llm_output": "details", "cigarette_count": 0,
              "sleep_start": None, "sleep_end": None, "events": [],
              "corrected_segments": []}
    with pytest.raises(ValueError, match="invalid field types"):
        parse_llm_output(json.dumps(result))

    result["summary"] = "ok"
    result["events"] = ["not an event object"]
    with pytest.raises(ValueError, match="events must be objects"):
        parse_llm_output(json.dumps(result))

def test_timestamp_map_restores_recording_time():
    lines = [{"start": 2.0, "end": 4.0}]
    mapping = [{"clean_start": 0.0, "clean_end": 5.0, "orig_start": 10.0,
                "source_start": "2026-12-30T13:00:00+05:30"}]
    mapped = map_recording_times(lines, mapping)
    assert mapped[0]["recorded_start"] == "2026-12-30T13:00:12+05:30"
    assert mapped[0]["recorded_end"] == "2026-12-30T13:00:14+05:30"

def test_drive_guard_never_deletes_without_remote():
    ok, why = remote_ready()
    if not ok:
        assert "kept" in why or "not" in why

def test_drive_guard_rejects_nonpersonal_account(monkeypatch):
    import pipeline.drive_upload as drive_upload

    def fake_run(args, **kwargs):
        class Result:
            stdout = ("gdrive-personal:\n" if args[1] == "listremotes"
                      else json.dumps({"Email": "work@example.com"}))
        return Result()

    monkeypatch.setattr(drive_upload.subprocess, "run", fake_run)
    ok, why = drive_upload.remote_ready()
    assert not ok and "Raw audio kept" in why

def test_upload_does_not_delete_raw_for_wrong_account(tmp_path, monkeypatch):
    import pipeline.drive_upload as drive_upload

    def fake_run(args, **kwargs):
        class Result:
            stdout = ("gdrive-personal:\n" if args[1] == "listremotes"
                      else json.dumps({"Email": "work@example.com"}))
        return Result()

    raw, cleaned = tmp_path / "raw.wav", tmp_path / "cleaned.mp3"
    raw.write_bytes(b"raw")
    cleaned.write_bytes(b"cleaned")
    monkeypatch.setattr(drive_upload.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError, match="not verified"):
        drive_upload.upload_and_delete_raw(cleaned, raw=raw)
    assert raw.exists()

def test_drive_guard_accepts_only_verified_personal_account(monkeypatch):
    import pipeline.drive_upload as drive_upload

    def fake_run(args, **kwargs):
        class Result:
            stdout = ("gdrive-personal:\n" if args[1] == "listremotes"
                      else json.dumps({"Email": "shreyanshmishra2810@gmail.com"}))
        return Result()

    monkeypatch.setattr(drive_upload.subprocess, "run", fake_run)
    assert drive_upload.remote_ready() == (True, "ok")

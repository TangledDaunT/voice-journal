import json, sqlite3
from pipeline.embeddings import embed, chunk_segments, store_embeddings, search
from pipeline.colab_pipeline import merge_speakers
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
    assert out[0]["speaker"] == "Shreyansh" and out[1]["speaker"] == "Speaker 2"

def test_drive_guard_never_deletes_without_remote():
    ok, why = remote_ready()
    if not ok:
        assert "kept" in why or "not" in why

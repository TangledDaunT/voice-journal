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
    assert merge_speakers(lines, turns)[0]["speaker"] == "Unknown"


def test_local_transcriber_uses_unknown_when_diarization_does_not_overlap(monkeypatch):
    import importlib
    import sys
    import types

    class FakeWhisperModel:
        def __init__(self, *args, **kwargs):
            pass

        def transcribe(self, *args, **kwargs):
            segment = types.SimpleNamespace(start=10, end=12, text="unmatched")
            return [segment], types.SimpleNamespace(language="en")

    fake_whisper = types.ModuleType("faster_whisper")
    fake_whisper.WhisperModel = FakeWhisperModel
    fake_diarize = types.ModuleType("pipeline.diarize")
    fake_diarize.diarize = lambda path: {"turns": [
        {"start": 0, "end": 2, "speaker": "Speaker 1", "name": "Shreyansh"},
    ]}
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_whisper)
    monkeypatch.setitem(sys.modules, "pipeline.diarize", fake_diarize)

    local_transcriber = importlib.import_module("pipeline.transcribe")

    assert local_transcriber.transcribe("audio.wav")["lines"][0]["speaker"] == "Unknown"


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


def test_hinglish_adapter_prompts_and_preserves_whisper_timing_confidence(monkeypatch):
    import sys
    import types

    import numpy as np
    from pipeline import colab_pipeline

    fake_torch = types.SimpleNamespace(
        float16="float16",
        cuda=types.SimpleNamespace(is_available=lambda: False, empty_cache=lambda: None),
    )
    fake_audio = types.ModuleType("faster_whisper.audio")
    fake_audio.decode_audio = lambda audio, sampling_rate: np.zeros(64000)
    fake_faster_whisper = types.ModuleType("faster_whisper")
    fake_faster_whisper.__path__ = []
    calls = {}

    token_ids = {
        "<|startoftranscript|>": 1,
        "<|hi|>": 2,
        "<|transcribe|>": 3,
        "<|notimestamps|>": 4,
    }

    class FakeTokenizer:
        def convert_tokens_to_ids(self, token):
            return token_ids[token]

        def __call__(self, token, add_special_tokens):
            assert token == "<|mixedcode|>"
            assert add_special_tokens is False
            return types.SimpleNamespace(input_ids=[5])

    class FakeProcessor:
        tokenizer = FakeTokenizer()
        feature_extractor = staticmethod(
            lambda audio, sampling_rate, return_tensors: types.SimpleNamespace(
                input_features=types.SimpleNamespace(
                    to=lambda **kwargs: calls.setdefault("feature_to", kwargs)
                )
            )
        )

        @classmethod
        def from_pretrained(cls, model_name):
            calls["processor_model"] = model_name
            return cls()

        def batch_decode(self, output, skip_special_tokens):
            assert skip_special_tokens is True
            return ["आज घर पर क्या बनाना है"]

    class FakeModel:
        @classmethod
        def from_pretrained(cls, model_name, **kwargs):
            calls["model_load"] = (model_name, kwargs)
            return cls()

        def to(self, device):
            calls["device"] = device
            return self

        def eval(self):
            return self

        def generate(self, **kwargs):
            calls.setdefault("prompts", []).append(kwargs["decoder_input_ids"])
            return ["generated"]

    fake_torch.tensor = lambda value, **kwargs: value
    fake_torch.long = "long"

    monkeypatch.setitem(
        sys.modules, "transformers",
        types.SimpleNamespace(
            WhisperForConditionalGeneration=FakeModel,
            WhisperProcessor=FakeProcessor,
        ),
    )
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_faster_whisper)
    monkeypatch.setitem(sys.modules, "faster_whisper.audio", fake_audio)
    lines = [
        {
            "start": 0.5, "end": 1.5, "text": "The translation may have lost the Hindi words.",
            "confidence": 0.6, "confidence_source": "faster-whisper/large-v3",
        },
        {"start": 1.5, "end": 2.5, "text": "आज घर पर क्या बनाना है", "confidence": 0.95},
        {
            "start": 2.5, "end": 3.5, "text": "Aaj ghar pe kya banana hai?",
            "confidence": 0.9, "words": [{"w": "Aaj", "start": 2.5, "end": 2.7}],
        },
    ]

    result = colab_pipeline._hindi_whisper_pass("cleaned.mp3", lines, language="en")

    assert [line["text"] for line in result] == ["आज घर पर क्या बनाना है"] * 3
    assert result[0]["whisper_text"] == "The translation may have lost the Hindi words."
    assert result[0]["confidence"] == 0.6
    assert result[0]["confidence_source"] == "faster-whisper/large-v3"
    assert result[2]["start"] == 2.5 and result[2]["end"] == 3.5
    assert result[2]["whisper_words"] == [{"w": "Aaj", "start": 2.5, "end": 2.7}]
    assert all(line["asr_model"] == colab_pipeline.HINDI_ASR_MODEL for line in result)
    assert calls["processor_model"] == colab_pipeline.HINDI_ASR_MODEL
    assert calls["model_load"] == (
        colab_pipeline.HINDI_ASR_MODEL,
        {"torch_dtype": "float16", "attn_implementation": "sdpa"},
    )
    assert calls["device"] == "cuda"
    assert calls["prompts"] == [
        [[1, 2, 3, 4]],
        [[1, 2, 3, 4]],
        [[1, 2, 5, 3, 4]],
    ]

    confidently_english = [{
        "start": 0.5, "end": 1.5, "text": "Whisper translated this into English.",
        "confidence": 0.95,
    }]
    forced = colab_pipeline._hindi_whisper_pass(
        "cleaned.mp3", confidently_english, language="hi"
    )
    assert forced[0]["text"] == "आज घर पर क्या बनाना है"
    assert calls["prompts"][-1] == [[1, 2, 3, 4]]


def test_hindi_language_refines_every_segment_and_adapter_errors_keep_large_v3(
    monkeypatch, capsys
):
    from pipeline import colab_pipeline

    calls = []

    def fake_refine(audio, lines, language):
        calls.append((audio, language, len(lines)))
        lines[0]["text"] = "partially refined"
        raise RuntimeError("model load failed")

    monkeypatch.setattr(colab_pipeline, "_hindi_whisper_pass", fake_refine)
    lines = [{
        "start": 0, "end": 1, "text": "English translation without Hinglish cues.",
        "confidence": 0.95,
    }]

    result = colab_pipeline._refine_hindi_with_fallback("cleaned.mp3", lines, "hi")

    assert result == [{
        "start": 0, "end": 1, "text": "English translation without Hinglish cues.",
        "confidence": 0.95,
    }]
    assert calls == [("cleaned.mp3", "hi", 1)]
    assert "model load failed" in capsys.readouterr().err


def test_qwen_falls_back_only_for_cuda_oom(monkeypatch):
    import sys
    import types
    from pipeline import colab_pipeline

    class FakeOutOfMemoryError(RuntimeError):
        pass

    fake_torch = types.SimpleNamespace(
        cuda=types.SimpleNamespace(
            OutOfMemoryError=FakeOutOfMemoryError,
            is_available=lambda: False,
            empty_cache=lambda: None,
        )
    )
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.delenv("VJ_SUMMARY_MODEL", raising=False)
    calls = []

    def fake_summary(lines, esp32, date, model):
        calls.append(model)
        if model == colab_pipeline.WEEKLY_SUMMARY_MODEL:
            raise FakeOutOfMemoryError("CUDA out of memory")
        return {"summary_model": model}

    monkeypatch.setattr(colab_pipeline, "_llm_understand_with_model", fake_summary)
    assert colab_pipeline.llm_understand([], {}, "2026-12-30", tier="weekly") == {
        "summary_model": colab_pipeline.SUMMARY_FALLBACK_MODEL,
    }
    assert calls == [
        colab_pipeline.WEEKLY_SUMMARY_MODEL,
        colab_pipeline.SUMMARY_FALLBACK_MODEL,
    ]

    calls.clear()

    def non_oom(lines, esp32, date, model):
        calls.append(model)
        raise RuntimeError("invalid AWQ config")

    monkeypatch.setattr(colab_pipeline, "_llm_understand_with_model", non_oom)
    with pytest.raises(RuntimeError, match="invalid AWQ config"):
        colab_pipeline.llm_understand([], {}, "2026-12-30", tier="weekly")
    assert calls == [colab_pipeline.WEEKLY_SUMMARY_MODEL]


def test_qwen_awq_loader_uses_native_awq_config(monkeypatch):
    import sys
    import types
    from pipeline import colab_pipeline

    calls = {}

    class FakeQuantConfig:
        def __init__(self, **kwargs):
            self.values = kwargs

    fake_torch = types.SimpleNamespace(float16="float16")
    monkeypatch.setitem(sys.modules, "torch", fake_torch)

    def fake_pipeline(*args, **kwargs):
        calls["args"] = args
        calls["kwargs"] = kwargs
        return object()

    monkeypatch.setitem(
        sys.modules, "transformers",
        types.SimpleNamespace(
            pipeline=fake_pipeline,
            AwqConfig=FakeQuantConfig,
            BitsAndBytesConfig=FakeQuantConfig,
        ),
    )

    colab_pipeline._load_summary_pipeline(colab_pipeline.WEEKLY_SUMMARY_MODEL)

    config = calls["kwargs"]["model_kwargs"]["quantization_config"].values
    assert calls["kwargs"]["device_map"] == "auto"
    assert config == {
        "bits": 4,
        "group_size": 128,
        "zero_point": True,
        "version": "gemm",
        "modules_to_not_convert": [],
    }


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

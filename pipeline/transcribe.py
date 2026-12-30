"""Local transcription with media filtering before persistent speaker identity."""
import hashlib
from pathlib import Path

from faster_whisper import WhisperModel

from .diarize import diarize
from .enrollment import load_enrollment
from .media import remove_media_segments
from .speaker_prior import identify_after_media


def _source_hash(path):
    source = Path(path)
    digest = hashlib.sha256()
    if source.is_file():
        with source.open("rb") as audio:
            for block in iter(lambda: audio.read(1024 * 1024), b""):
                digest.update(block)
    else:
        digest.update(str(source).encode("utf-8"))
    return digest.hexdigest()


def transcribe(path):
    model = WhisperModel(
        "MSpider3/whisper-hindi2hinglish-swift-ct2",
        device="cpu", compute_type="int8", cpu_threads=4,
    )
    segments, info = model.transcribe(
        path, beam_size=1, language="en",
        condition_on_previous_text=False, vad_filter=True,
    )
    lines = [
        {"start": round(segment.start, 2), "end": round(segment.end, 2),
         "text": segment.text.strip()}
        for segment in segments
    ]
    diarization = diarize(path)
    turns = diarization.get("turns", [])
    for line in lines:
        best, best_overlap = None, 0.0
        for turn in turns:
            overlap = min(line["end"], turn["end"]) - max(line["start"], turn["start"])
            if overlap > best_overlap:
                best, best_overlap = turn, overlap
        line["speaker"] = "Unknown"
        if best and best.get("cluster_id"):
            line["cluster_id"] = best["cluster_id"]

    lines, media_audit = remove_media_segments(lines)
    source_hash = _source_hash(path)
    profiles = {
        cluster: {
            **profile, "audio_path": str(path), "offset": 0.0,
            "source_hash": source_hash,
        }
        for cluster, profile in diarization.get("cluster_profiles", {}).items()
    }
    if profiles and any(line.get("cluster_id") for line in lines):
        identify_after_media(
            lines, profiles, list(load_enrollment()["people"].values()),
            source_hash,
        )
    return {
        "file": str(path),
        "lines": lines,
        "turns": turns,
        "media_audit": media_audit,
        "language": getattr(info, "language", "unknown"),
    }

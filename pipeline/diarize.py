"""Local diarization: pyannote segmentation + ERes2Net embeddings via sherpa-onnx (CPU, i3-feasible)."""
import json
import numpy as np
from .config import MODELS

def _diarizer(num_speakers=-1, threshold=0.65):
    import sherpa_onnx

    cfg = sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            num_threads=4,
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                model=str(MODELS / "segmentation.int8.onnx"))),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(MODELS / "embedding.onnx"), num_threads=4),
        clustering=sherpa_onnx.FastClusteringConfig(num_clusters=num_speakers, threshold=threshold),
        min_duration_on=0.3, min_duration_off=0.5)
    return sherpa_onnx.OfflineSpeakerDiarization(cfg)
def _embedding(audio, sr):
    import sherpa_onnx

    cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(MODELS / "embedding.onnx"), num_threads=4)
    ex = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
    stream = ex.create_stream()
    stream.accept_waveform(sr, audio)
    stream.input_finished()
    return np.array(ex.compute(stream))
def diarize(path):
    import soundfile as sf

    x, sr = sf.read(path); x = x.astype(np.float32)
    if x.ndim > 1: x = x.mean(axis=1)
    result = _diarizer().process(x).sort_by_start_time()
    turns = [{"start": round(s.start, 2), "end": round(s.end, 2), "cluster": s.speaker} for s in result]
    clusters = sorted({t["cluster"] for t in turns})
    durations = {
        cluster: sum(t["end"] - t["start"] for t in turns if t["cluster"] == cluster)
        for cluster in clusters
    }
    for t in turns:
        t["cluster_id"] = str(t.pop("cluster"))
        t["speaker"] = "Unknown"
        t["speaker_role"] = "unresolved"
    profiles = {
        cluster: {
            "local_cluster_id": cluster,
            "duration": next(
                (duration for key, duration in durations.items() if str(key) == cluster),
                0.0,
            ),
        }
        for cluster in {turn["cluster_id"] for turn in turns}
    }
    return {"file": str(path), "turns": turns, "cluster_profiles": profiles}


def profiles_after_media(segments, profiles):
    """Build embeddings from retained transcript intervals, never from excluded media."""
    import soundfile as sf

    intervals = {}
    for segment in segments:
        cluster = segment.get("cluster_id")
        profile = profiles.get(cluster)
        if not cluster or not isinstance(profile, dict) or not profile.get("audio_path"):
            continue
        try:
            start = float(segment["start"]) - float(profile.get("offset", 0))
            end = float(segment["end"]) - float(profile.get("offset", 0))
        except (KeyError, TypeError, ValueError):
            continue
        if end > start:
            intervals.setdefault(cluster, []).append((profile["audio_path"], start, end))

    audio_cache = {}
    resolved = {}
    for cluster, spans in intervals.items():
        path = spans[0][0]
        if any(span[0] != path for span in spans):
            raise ValueError(f"speaker cluster {cluster!r} maps to multiple audio files")
        if path not in audio_cache:
            audio, sample_rate = sf.read(path, dtype="float32")
            if audio.ndim > 1:
                audio = audio.mean(axis=1)
            audio_cache[path] = (audio, sample_rate)
        audio, sample_rate = audio_cache[path]
        parts = [
            audio[max(0, int(start * sample_rate)):min(len(audio), int(end * sample_rate))]
            for _, start, end in spans
        ]
        parts = [part for part in parts if len(part) >= int(0.3 * sample_rate)]
        if parts and sum(len(part) for part in parts) >= sample_rate:
            resolved[cluster] = {
                **profiles[cluster],
                "embedding": _embedding(np.concatenate(parts)[:sample_rate * 30], sample_rate).tolist(),
            }
    return {
        cluster: (
            resolved[cluster] if cluster in resolved else profile
        )
        for cluster, profile in profiles.items()
        if cluster in resolved or profile.get("embedding")
    }
if __name__ == "__main__":
    import sys; print(json.dumps(diarize(sys.argv[1]), indent=1))

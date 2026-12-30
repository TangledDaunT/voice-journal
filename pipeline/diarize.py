"""Local diarization: pyannote segmentation + ERes2Net embeddings via sherpa-onnx (CPU, i3-feasible)."""
import json
import numpy as np, soundfile as sf
import sherpa_onnx
from .config import MODELS
from .speakers import match_or_add
def _diarizer(num_speakers=-1, threshold=0.5):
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
    cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(MODELS / "embedding.onnx"), num_threads=4)
    ex = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
    stream = ex.create_stream()
    stream.accept_waveform(sr, audio)
    stream.input_finished()
    return np.array(ex.compute(stream))
def diarize(path):
    x, sr = sf.read(path); x = x.astype(np.float32)
    if x.ndim > 1: x = x.mean(axis=1)
    result = _diarizer().process(x).sort_by_start_time()
    turns = [{"start": round(s.start, 2), "end": round(s.end, 2), "cluster": s.speaker} for s in result]
    identity = {}
    for c in sorted({t["cluster"] for t in turns}):
        parts = [x[int(t["start"]*sr):int(t["end"]*sr)] for t in turns if t["cluster"] == c and t["end"]-t["start"] > 0.5]
        if not parts: continue
        emb = _embedding(np.concatenate(parts)[:sr*30], sr)
        sid, name, sim = match_or_add(emb.tolist())
        identity[c] = {"speaker": sid, "name": name, "match_similarity": round(sim, 3)}
    for t in turns:
        t.update(identity.get(t["cluster"], {"speaker": "Speaker ?", "name": "Speaker ?"}))
    return {"file": str(path), "turns": turns, "speakers": identity}
if __name__ == "__main__":
    import sys; print(json.dumps(diarize(sys.argv[1]), indent=1))

"""Local Swift transcription fallback when Colab is unavailable.

Transcribes a packaged bundle cleaned.mp3 on the HP with the local
Hindi2Hinglish Swift model, writes result.json in the Colab result format
and imports it so the dashboard shows a transcript. No API keys, no cloud.
"""
import json, math, sys
from pathlib import Path
from .config import DATA

def transcribe_bundle(date):
    bundle = DATA / "colab-bundles" / date
    audio = bundle / "cleaned.mp3"
    manifest = json.loads((bundle / "manifest.json").read_text())
    from faster_whisper import WhisperModel
    model = WhisperModel("MSpider3/whisper-hindi2hinglish-swift-ct2",
                         device="cpu", compute_type="int8", cpu_threads=4)
    raw, info = model.transcribe(str(audio), beam_size=1, language="en",
                                 condition_on_previous_text=False, vad_filter=True)
    segments = []
    for seg in raw:
        text = seg.text.strip()
        if not text:
            continue
        segments.append({"start": round(seg.start, 2), "end": round(seg.end, 2),
                         "text": text, "speaker": "Unknown",
                         "confidence": round(math.exp(seg.avg_logprob), 3)})
        if len(segments) % 200 == 0:
            print(f"segments so far: {len(segments)} at {seg.end:.0f}s", flush=True)
    esp = manifest.get("esp32") or {}
    result = {"date": date, "segments": segments, "esp32": esp,
              "cigarette_count": len(esp.get("cigarettes", [])),
              "model": {"transcription": "local whisper-hindi2hinglish-swift (Colab fallback)",
                        "summarization": None}}
    out = bundle / "result.json"
    out.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    from .db import import_colab_result
    import_colab_result(out)
    print(json.dumps({"date": date, "segments": len(segments)}))
    return len(segments)

if __name__ == "__main__":
    transcribe_bundle(sys.argv[1])

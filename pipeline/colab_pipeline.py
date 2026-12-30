"""Predefined daily Google Colab job: big Whisper + speaker merge + 7B LLM.

Run INSIDE Colab on an NVIDIA GPU runtime (same code every day):
    !python colab_pipeline.py --date 2026-12-30 --audio cleaned.mp3 \
        --manifest manifest.json --esp32 esp32_events.json --out result.json

- Transcription: faster-whisper large-v3 (biggest practical Whisper) float16,
  word timestamps, Hindi/Hinglish auto language.
- Speaker classification happens locally on HP first (persistent identities);
  if a diarization JSON is passed it is merged by time overlap. Colab never
  invents speaker names.
- LLM: Qwen2.5-7B-Instruct corrects unclear words with ESP32 room context,
  summarizes, extracts cigarettes/sleep/presence/topics as structured JSON.
- Output result.json is imported on HP by pipeline.db.import_colab_result,
  which also embeds chunks into the local vector store.
Nothing here fakes GPU/auth: if CUDA is absent it exits with a clear error.
"""
import argparse, json, sys
from datetime import datetime, timedelta

def transcribe(audio):
    import torch
    if not torch.cuda.is_available():
        sys.exit("ERROR: no NVIDIA GPU in this Colab runtime. Runtime > Change runtime type > GPU, then rerun.")
    from faster_whisper import WhisperModel
    model = WhisperModel("large-v3", device="cuda", compute_type="float16")
    segs, info = model.transcribe(audio, beam_size=5, word_timestamps=True,
                                  condition_on_previous_text=False, vad_filter=True)
    return [{"start": round(s.start, 2), "end": round(s.end, 2),
             "text": s.text.strip(),
             "words": [{"w": w.word, "start": round(w.start, 2), "end": round(w.end, 2)}
                       for w in (s.words or [])]} for s in segs], info.language

def merge_speakers(lines, turns):
    for ln in lines:
        best, best_ov = None, 0.0
        for t in turns or []:
            ov = min(ln["end"], t["end"]) - max(ln["start"], t["start"])
            if ov > best_ov:
                best, best_ov = t, ov
        ln["speaker"] = (best.get("name") or best.get("speaker")) if best else "Speaker ?"
    return lines

def map_recording_times(lines, timestamp_map):
    def find_entry(value, is_end):
        for entry in timestamp_map:
            start, end = entry["clean_start"], entry["clean_end"]
            matches = start <= value <= end if is_end else start <= value < end
            if matches:
                return entry
        return None

    for line in lines:
        start, end = line["start"], line["end"]
        start_entry, end_entry = find_entry(start, False), find_entry(end, True)
        if not start_entry or not end_entry:
            continue
        start_time = datetime.fromisoformat(start_entry["source_start"])
        end_time = datetime.fromisoformat(end_entry["source_start"])
        line["recorded_start"] = (
            start_time + timedelta(seconds=start_entry["orig_start"] +
                                   start - start_entry["clean_start"])
        ).isoformat()
        line["recorded_end"] = (
            end_time + timedelta(seconds=end_entry["orig_start"] +
                                 end - end_entry["clean_start"])
        ).isoformat()
    return lines

def parse_llm_output(out):
    try:
        result = json.loads(out[out.index("{"):out.rindex("}") + 1])
    except (ValueError, json.JSONDecodeError) as ex:
        raise ValueError("Qwen returned invalid structured JSON") from ex
    required = {"summary", "llm_output", "cigarette_count", "sleep_start",
                "sleep_end", "events", "corrected_segments"}
    if not isinstance(result, dict) or not required.issubset(result):
        raise ValueError("Qwen JSON is missing required daily-summary fields")
    if (not isinstance(result["cigarette_count"], int) or
            isinstance(result["cigarette_count"], bool) or
            not isinstance(result["events"], list) or
            not isinstance(result["corrected_segments"], list)):
        raise ValueError("Qwen JSON has invalid field types")
    return result

def llm_understand(lines, esp32, date):
    from transformers import pipeline
    import torch
    llm = pipeline("text-generation", model="Qwen/Qwen2.5-7B-Instruct",
                   device_map="auto", torch_dtype=torch.float16)
    prompt = (
        "You analyse one day (13:00-03:00 IST) of a Hindi/Hinglish voice journal.\n"
        f"Date: {date}\nTranscript segments (start/end seconds, speaker, text):\n"
        + json.dumps([{k: s[k] for k in ('start', 'end', 'speaker', 'text')} for s in lines],
                     ensure_ascii=False)
        + "\nESP32 room data (MQ2 cigarette spikes, light, motion, sleep):\n"
        + json.dumps(esp32, ensure_ascii=False)
        + "\nReturn ONLY valid JSON with keys: summary (string), llm_output (detailed "
          "timeline string), cigarette_count (int), sleep_start, sleep_end, "
          "events [{ts,type,detail}], corrected_segments [{start,end,speaker,"
          "corrected_text}] for segments whose unclear words you fixed using room "
          "context. Cigarette = MQ2 delta>=70 sustained; sleep = dark + no motion. "
          "Do not invent people or events not supported by data.")
    out = llm([{"role": "user", "content": prompt}], max_new_tokens=3000,
              do_sample=False)[0]["generated_text"][-1]["content"]
    return parse_llm_output(out)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True)
    ap.add_argument("--audio", required=True)
    ap.add_argument("--manifest")
    ap.add_argument("--esp32", required=True)
    ap.add_argument("--diarization")
    ap.add_argument("--out", default="result.json")
    a = ap.parse_args()
    lines, lang = transcribe(a.audio)
    turns = json.load(open(a.diarization)).get("turns", []) if a.diarization else []
    lines = merge_speakers(lines, turns)
    esp32 = json.load(open(a.esp32))
    result = llm_understand(lines, esp32, a.date)
    corrected = {(c.get("start"), c.get("end")): c.get("corrected_text")
                 for c in result.pop("corrected_segments", [])}
    for ln in lines:
        ln["corrected_text"] = corrected.get((ln["start"], ln["end"]))
    if a.manifest:
        with open(a.manifest) as f:
            manifest = json.load(f)
        map_recording_times(lines, manifest.get("timestamp_map", []))
    result.update({"date": a.date, "language": lang, "segments": lines,
                   "esp32": esp32})
    json.dump(result, open(a.out, "w"), ensure_ascii=False, indent=1)
    print(f"Wrote {a.out}: {len(lines)} segments, cigarettes={result.get('cigarette_count')}")

if __name__ == "__main__":
    main()

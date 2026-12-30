"""Predefined daily Google Colab job: Whisper large-v3 + speaker merge + 7B LLM.

Run INSIDE Colab on an NVIDIA GPU runtime (same code every day):
    !python colab_pipeline.py --date 2026-12-30 --audio cleaned.mp3 \
        --manifest manifest.json --esp32 esp32_events.json \
        --diarization diarization.json --out result.json

- Transcription: faster-whisper large-v3 (biggest practical Whisper) float16,
  word timestamps, Hindi/Hinglish auto language.
- Speaker classification happens locally on HP first (persistent Speaker N IDs);
  diarization turns are merged by time overlap. Colab keeps IDs separate from
  optional display names so users can rename speakers later in the dashboard.
- LLM: Qwen2.5-7B-Instruct corrects unclear words with ESP32 room context,
  summarizes, extracts cigarettes/sleep/presence/topics as structured JSON.
- Output result.json is imported on HP by pipeline.db.import_colab_result,
  which also embeds chunks into the local vector store.
Nothing here fakes GPU/auth: if CUDA is absent it exits with a clear error.
"""
import argparse, json, re, sys
from datetime import datetime, timedelta

def transcribe(audio):
    import torch
    if not torch.cuda.is_available():
        sys.exit("ERROR: no NVIDIA GPU in this Colab runtime. Runtime > Change runtime type > GPU, then rerun.")
    from faster_whisper import WhisperModel
    model = WhisperModel("large-v3", device="cuda", compute_type="float16")
    segs, info = model.transcribe(audio, beam_size=5, word_timestamps=True,
                                  condition_on_previous_text=False, vad_filter=True)
    lines = [{"start": round(s.start, 2), "end": round(s.end, 2),
              "text": s.text.strip(),
              "words": [{"w": w.word, "start": round(w.start, 2), "end": round(w.end, 2)}
                        for w in (s.words or [])]} for s in segs]
    language = info.language
    del model
    torch.cuda.empty_cache()
    return lines, language

def merge_speakers(lines, turns):
    for ln in lines:
        best, best_ov = None, 0.0
        for t in turns or []:
            ov = min(ln["end"], t["end"]) - max(ln["start"], t["start"])
            if ov > best_ov:
                best, best_ov = t, ov
        ln["speaker"] = (best.get("speaker") or best.get("name")) if best else "Speaker ?"
        if best and best.get("name"):
            ln["speaker_name"] = best["name"]
    return lines

_STRONG_MEDIA_CUES = (
    (re.compile(r"\bwelcome back to (?:my|the) channel\b", re.I), "channel introduction"),
    (re.compile(r"\blike (?:and|&) subscribe\b|\bsubscribe to (?:my|the) channel\b", re.I),
     "channel call-to-action"),
    (re.compile(r"\b(?:game over|mission complete|level complete|you win|you lose)\b", re.I),
     "game narration"),
    (re.compile(r"\bthis (?:video|episode|reel|gameplay)\b", re.I), "media narration"),
    (re.compile(r"\b(?:in|iss) (?:this|the|yeh) (?:video|reel|gameplay|movie|episode)\b", re.I),
     "media narration"),
    (re.compile(r"\b(?:video|reel|gameplay|movie) mein\b", re.I), "media narration"),
)
_WEAK_MEDIA_CUES = (
    re.compile(r"\b(?:youtube|stream|streaming|gameplay|trailer|reel)\b", re.I),
    re.compile(r"\b(?:subscribe|channel|player one|round begins|next level)\b", re.I),
)

def classify_media_context(text):
    """Conservative transcript-only check; ambiguous speech remains in the journal."""
    text = text or ""
    for pattern, reason in _STRONG_MEDIA_CUES:
        if pattern.search(text):
            return {"is_media": True, "confidence": 0.95, "reason": reason}
    if all(pattern.search(text) for pattern in _WEAK_MEDIA_CUES):
        return {"is_media": True, "confidence": 0.85, "reason": "multiple media cues"}
    return {"is_media": False, "confidence": 0.0, "reason": None}

def remove_media_segments(segments):
    kept, audit = [], []
    for segment in segments:
        result = classify_media_context(segment.get("text", ""))
        if result["is_media"]:
            audit.append({
                "start": segment.get("start"), "end": segment.get("end"),
                "speaker": segment.get("speaker", "Unknown"),
                "text": segment.get("text", ""), "reason": result["reason"],
                "confidence": result["confidence"],
            })
        else:
            kept.append(segment)
    return kept, audit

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

def _parse_json_object(out):
    try:
        result = json.loads(out[out.index("{"):out.rindex("}") + 1])
    except (ValueError, json.JSONDecodeError) as ex:
        raise ValueError("Qwen returned invalid structured JSON") from ex
    if not isinstance(result, dict):
        raise ValueError("Qwen JSON must be an object")
    return result

def parse_llm_output(out):
    result = _parse_json_object(out)
    required = {"summary", "llm_output", "cigarette_count", "sleep_start",
                "sleep_end", "events", "corrected_segments"}
    if not required.issubset(result):
        raise ValueError("Qwen JSON is missing required daily-summary fields")
    if (not isinstance(result["summary"], str) or
            not isinstance(result["llm_output"], str) or
            not isinstance(result["cigarette_count"], int) or
            isinstance(result["cigarette_count"], bool) or
            not isinstance(result["events"], list) or
            not isinstance(result["corrected_segments"], list)):
        raise ValueError("Qwen JSON has invalid field types")
    if any(not isinstance(event, dict) for event in result["events"]):
        raise ValueError("Qwen JSON events must be objects")
    if any(not isinstance(segment, dict) for segment in result["corrected_segments"]):
        raise ValueError("Qwen JSON corrected_segments must be objects")
    return result

def _transcript_batches(lines, max_chars=12000):
    batches, current, chars = [], [], 0
    for line in lines:
        item = {key: line[key] for key in ("start", "end", "speaker", "text")}
        item_chars = len(json.dumps(item, ensure_ascii=False))
        if current and chars + item_chars > max_chars:
            batches.append(current)
            current, chars = [], 0
        current.append(item)
        chars += item_chars
    if current:
        batches.append(current)
    return batches

def _generate_json(llm, prompt, max_new_tokens):
    for attempt in range(3):
        ask = prompt if attempt == 0 else prompt + "\nIMPORTANT: previous output was invalid JSON. Return one valid JSON object only, double quotes, no trailing commas, no comments."
        generated = llm([{"role": "user", "content": ask}],
                        max_new_tokens=max_new_tokens, do_sample=False)[0]["generated_text"]
        text = generated[-1]["content"] if isinstance(generated, list) else generated
        try:
            return _parse_json_object(text)
        except ValueError:
            if attempt == 2:
                raise

def llm_understand(lines, esp32, date):
    from transformers import pipeline
    import torch
    from transformers import BitsAndBytesConfig
    quantization = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_compute_dtype=torch.float16,
    )
    llm = pipeline("text-generation", model="Qwen/Qwen2.5-7B-Instruct",
                   device_map="auto", torch_dtype=torch.float16,
                   model_kwargs={"quantization_config": quantization})
    corrections, reports = [], []
    for batch in _transcript_batches(lines):
        prompt = (
            "You clean and summarize one part of a Hindi/Hinglish voice journal. "
            "Do not invent people or events. Fix only clear recognition errors.\n"
            f"Date: {date}\nTranscript segments:\n"
            + json.dumps(batch, ensure_ascii=False)
            + '\nReturn ONLY JSON: {"summary": string, "timeline": string, '
              '"corrected_segments": [{"start": number, "end": number, '
              '"speaker": string, "corrected_text": string}]}. Include only '
              "segments whose wording you actually corrected.")
        part = _generate_json(llm, prompt, max_new_tokens=1200)
        if (not isinstance(part.get("summary"), str) or
                not isinstance(part.get("timeline"), str) or
                not isinstance(part.get("corrected_segments"), list) or
                any(not isinstance(item, dict) for item in part["corrected_segments"])):
            raise ValueError("Qwen JSON has invalid transcript-chunk fields")
        reports.append({"summary": part["summary"], "timeline": part["timeline"]})
        corrections.extend(part["corrected_segments"])

    prompt = (
        "Create the daily Hindi/Hinglish voice-journal result for this date. "
        "The transcript notes are summaries of consecutive transcript chunks. "
        "Use ESP32 data as evidence for cigarette and sleep events; distinguish "
        "sensor evidence from speech. Do not infer a cigarette count from speech "
        "alone or invent missing sensor readings.\n"
        f"Date: {date}\nTranscript chunk notes:\n"
        + json.dumps(reports, ensure_ascii=False)
        + "\nESP32 room data (MQ2 cigarette spikes, light, motion, sleep):\n"
        + json.dumps(esp32, ensure_ascii=False)
        + '\nReturn ONLY valid JSON with keys: summary (string), llm_output '
          "(detailed timeline string), cigarette_count (int), sleep_start, "
          "sleep_end, events [{ts,type,detail}], corrected_segments []. "
          "Cigarette = MQ2 delta>=70 sustained; sleep = dark + no motion.")
    result = parse_llm_output(json.dumps(_generate_json(llm, prompt, max_new_tokens=3000),
                                         ensure_ascii=False))
    result["corrected_segments"] = corrections + result["corrected_segments"]
    return result

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True)
    ap.add_argument("--audio", required=True)
    ap.add_argument("--manifest")
    ap.add_argument("--esp32", required=True)
    ap.add_argument("--diarization", required=True)
    ap.add_argument("--out", default="result.json")
    a = ap.parse_args()
    try:
        datetime.strptime(a.date, "%Y-%m-%d")
    except ValueError:
        ap.error("--date must be YYYY-MM-DD")
    lines, lang = transcribe(a.audio)
    with open(a.diarization) as f:
        turns = json.load(f).get("turns", [])
    lines = merge_speakers(lines, turns)
    lines, media_audit = remove_media_segments(lines)
    with open(a.esp32) as f:
        esp32 = json.load(f)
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
                   "media_audit": media_audit,
                   "esp32": esp32, "model": {
                       "transcription": "faster-whisper/large-v3",
                       "summarization": "Qwen/Qwen2.5-7B-Instruct"}})
    with open(a.out, "w") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print(f"Wrote {a.out}: {len(lines)} segments, cigarettes={result.get('cigarette_count')}")

if __name__ == "__main__":
    main()

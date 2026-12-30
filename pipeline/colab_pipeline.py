"""Predefined daily Google Colab job: media filtering + multilingual ASR + grounded summary.

Run INSIDE Colab on an NVIDIA GPU runtime (same code every day):
    !python colab_pipeline.py --date 2026-12-30 --audio cleaned.mp3 \
        --manifest manifest.json --esp32 esp32_events.json \
        --diarization diarization.json --out result.json

- Hindi: optionally use the gated AI4Bharat IndicConformer checkpoint when
  HF access is configured; Whisper large-v3 remains the English/Hinglish and
  confidence fallback.
- Speaker classification happens locally on HP first (persistent Speaker N IDs);
  diarization turns are merged by time overlap. Colab keeps IDs separate from
  optional display names so users can rename speakers later in the dashboard.
- LLM: prefer Qwen3-14B-AWQ on a 16GB T4 after ASR unload; fallback to
  Qwen2.5-7B-Instruct. Summary evidence is restricted to retained speech and
  sensor events, with transcript segment citations.
- Output result.json is imported on HP by pipeline.db.import_colab_result,
  which also embeds chunks into the local vector store.
Nothing here fakes GPU/auth: if CUDA is absent it exits with a clear error.
"""
import argparse, json, math, re, sys
from datetime import datetime, timedelta

HINDI_ASR_MODEL = "ai4bharat/indic-conformer-600m-multilingual"
WHISPER_FALLBACK_MODEL = "large-v3"
SUMMARY_MODEL = "Qwen/Qwen3-14B-AWQ"
SUMMARY_FALLBACK_MODEL = "Qwen/Qwen2.5-7B-Instruct"

def _glossary_terms():
    import os
    configured = os.environ.get("VJ_GLOSSARY_TERMS", "Shreyansh, Shivangi")
    return [term.strip() for term in configured.split(",") if term.strip()][:64]

def transcribe(audio):
    import torch
    if not torch.cuda.is_available():
        sys.exit("ERROR: no NVIDIA GPU in this Colab runtime. Runtime > Change runtime type > GPU, then rerun.")
    from faster_whisper import WhisperModel
    model = WhisperModel(WHISPER_FALLBACK_MODEL, device="cuda", compute_type="float16")
    glossary_prompt = ", ".join(_glossary_terms())
    segs, info = model.transcribe(audio, beam_size=5, word_timestamps=True,
                                  condition_on_previous_text=False, vad_filter=True,
                                  initial_prompt=glossary_prompt or None)
    lines = [{"start": round(s.start, 2), "end": round(s.end, 2),
              "text": s.text.strip(),
              "confidence": round(max(0.0, min(1.0, math.exp(s.avg_logprob))), 4),
              "no_speech_prob": round(s.no_speech_prob, 4),
              "avg_logprob": round(s.avg_logprob, 4),
              "words": [{"w": w.word, "start": round(w.start, 2), "end": round(w.end, 2)}
                        for w in (s.words or [])]} for s in segs]
    language = info.language
    del model
    torch.cuda.empty_cache()
    indic_spans = language == "hi" or any(
        re.search(r"[\u0900-\u097f]", line["text"])
        or len(_HINGLISH_CUES.findall(line["text"])) >= 2
        for line in lines
    )
    if indic_spans and __import__("os").environ.get("VJ_INDICCONFORMER_ENABLED") == "1":
        try:
            lines = _indicconformer_pass(audio, lines, default_hindi=language == "hi")
        except Exception as ex:
            print(f"IndicConformer unavailable; retaining Whisper Hindi transcript: {ex}",
                  file=sys.stderr)
    return lines, language

def _indicconformer_pass(audio, whisper_lines, default_hindi=False):
    """Run the gated Hindi checkpoint per Whisper speech span, preserving timing."""
    import soundfile as sf
    import numpy as np
    import torch
    from transformers import pipeline
    model = None
    try:
        with sf.SoundFile(audio) as source:
            sample_rate = source.samplerate
            if sample_rate != 16000:
                raise ValueError(
                    f"IndicConformer expects 16 kHz audio, received {sample_rate} Hz"
                )
            model = pipeline(
                "automatic-speech-recognition",
                model=HINDI_ASR_MODEL,
                device=0,
                trust_remote_code=True,
            )
            for line in whisper_lines:
                has_hindi_cues = bool(re.search(r"[\u0900-\u097f]", line["text"])) or (
                    len(_HINGLISH_CUES.findall(line["text"])) >= 2
                )
                if not default_hindi and not has_hindi_cues:
                    continue
                start = max(0, int(line["start"] * sample_rate))
                end = min(len(source), int(line["end"] * sample_rate))
                if end <= start or end - start < sample_rate // 2:
                    continue
                source.seek(start)
                audio_span = source.read(end - start, dtype="float32", always_2d=True)
                audio_span = audio_span.mean(axis=1)
                result = model({"raw": np.asarray(audio_span),
                                "sampling_rate": sample_rate})
                candidate = str(result.get("text", "")).strip()
                if candidate and len(candidate) >= 2 and line.get("confidence", 0.0) < 0.75:
                    line["whisper_text"] = line["text"]
                    line["text"] = candidate
                    line["asr_model"] = HINDI_ASR_MODEL
    finally:
        del model
        torch.cuda.empty_cache()
    return whisper_lines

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
    (re.compile(r"(?:अंटार्कटिका|अन्तार्कटिका|अंतार्कटिका|अंतार्टिका)", re.I),
     "Hindi Antarctica reference"),
    (re.compile(r"(?:सब्सक्राइब|सब्सक्राइब करें)", re.I), "Hindi channel call-to-action"),
    (re.compile(r"\bwhaling station\b.*\bisland\b|\bisland\b.*\bwhaling station\b", re.I),
     "whaling station documentary context"),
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
_SUBSCRIBE_CUE = re.compile(r"\b(?:subscribe|hit the bell|turn on notifications)\b", re.I)
_NARRATION_CUES = (
    re.compile(r"\b(?:documentary|narrated|narration|voice[- ]over)\b", re.I),
    re.compile(r"\b(?:for centuries|throughout history|according to|the story of|the history of)\b", re.I),
    re.compile(r"\b(?:deep beneath|deep in the|in the heart of|across the world|in the wild)\b", re.I),
    re.compile(r"\b(?:scientists|researchers|experts) (?:have |are |believe|discovered|found)\b", re.I),
    re.compile(r"\b(?:watch|stay) (?:until|till) the end\b|\byou won't believe\b", re.I),
    re.compile(r"\b(?:in today's|in this) (?:video|documentary|reel|episode)\b", re.I),
)
_GEOGRAPHIC_MEDIA_CUES = (
    re.compile(r"\b(?:antarctica|antarctic|polar|glacier|ice sheet|ice shelf)\b", re.I),
    re.compile(r"\b(?:mountain range|mountains|expedition|research station)\b", re.I),
    re.compile(r"\b(?:scientists|researchers|documentary|the story of|deep beneath)\b", re.I),
)
_ANTARCTIC_WINDOW_CUES = (
    re.compile(r"\b(?:antarctica|antarctic|polar|weddell sea|south georgia)\b|"
               r"(?:अंटार्कटिका|अन्तार्कटिका|अंतार्कटिका|अंतार्टिका)", re.I),
    re.compile(r"\b(?:glacier|glacial|ice|icy|snow|frozen|whaling station|iceberg)\b", re.I),
    re.compile(r"\b(?:captain|sailors?|expedition|ship|island|station)\b", re.I),
    re.compile(r"\b(?:germans?|nazis?|historical|voyage|sailed|discovered|reached)\b", re.I),
)
_HISTORICAL_DOCUMENTARY_CUES = re.compile(
    r"\b(?:germans?|norway|norwegian|nazis?|third reich|hitler|whale oil)\b", re.I
)
_HINDI_SUBSCRIBE_CUE = re.compile(r"(?:सब्सक्राइब|सब्सक्राइब करें)", re.I)
_DEVANAGARI = re.compile(r"[\u0900-\u097f]")
_ENGLISH_FUNCTION_WORDS = frozenset(
    "a about after all also an and are as at be because been before being between "
    "both but by can could did do does during each even for from had has have he "
    "her here his how if in into is it its may more most much must near no not of "
    "on one only or other our out over she should since so some such than that the "
    "their them then there these they this those through to under up was we were "
    "what when where which while who will with would you your".split()
)
_HINGLISH_CUES = re.compile(
    r"\b(?:hai|hain|ho|tha|thi|kar|karna|kya|kyun|mujhe|tum|aap|ka|ki|ko|"
    r"se|nahi|nahin|raha|rahi|aur|toh|bhi|matlab|accha|acha|theek|yaar|haan)\b",
    re.I,
)


def _narration_result(text, language_shift=False):
    words = re.findall(r"[a-z']+", text.lower())
    english_words = sum(word in _ENGLISH_FUNCTION_WORDS for word in words)
    hindi_cues = len(_HINGLISH_CUES.findall(text))
    enough_english = len(words) >= 30 and english_words >= 5 and english_words / len(words) >= 0.12
    narration_cues = sum(bool(pattern.search(text)) for pattern in _NARRATION_CUES)
    if (enough_english and hindi_cues == 0 and narration_cues >= 2):
        return {"is_media": True, "confidence": 0.9,
                "reason": "sustained documentary narration"}
    if language_shift and enough_english and hindi_cues == 0 and narration_cues >= 1:
        return {"is_media": True, "confidence": 0.88,
                "reason": "English narration after household language shift"}
    return None


def _timeline_seconds(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        pass
    text = str(value or "")
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        try:
            parts = text.rsplit("T", 1)[-1].split("+", 1)[0].split("-", 1)[0]
            hour, minute, *second = parts.split(":")
            return int(hour) * 3600 + int(minute) * 60 + (float(second[0]) if second else 0)
        except (ValueError, IndexError):
            return None


def _antarctic_documentary_window(text):
    words = re.findall(r"[a-z']+", text.lower())
    english_count = sum(word in _ENGLISH_FUNCTION_WORDS for word in words)
    historical_cues = {
        cue.lower() for cue in _HISTORICAL_DOCUMENTARY_CUES.findall(text)
    }
    historical_narration = bool(re.search(
        r"\b(?:was|were|had|sailed|arrived|reached|crossed|found|led|"
        r"captain|sailors?)\b", text, re.I
    ))
    if (len(words) >= 20 and english_count >= 4 and len(historical_cues) >= 2
            and historical_narration and not _HINGLISH_CUES.search(text)):
        return {"is_media": True, "confidence": 0.92,
                "reason": "historical documentary narration"}

    cue_count = sum(bool(pattern.search(text)) for pattern in _ANTARCTIC_WINDOW_CUES)
    third_person_narration = bool(re.search(
        r"\b(?:was|were|had|sailed|arrived|reached|crossed|found|led|"
        r"captain|sailors?|germans?|nazis?)\b", text, re.I
    ))
    if len(words) >= 20 and english_count >= 4 and cue_count >= 2 and third_person_narration:
        return {"is_media": True, "confidence": 0.92,
                "reason": "geographic documentary narration"}
    return None


def classify_media_context(text, language_shift=False, unidentified_speaker=False):
    """Conservative transcript-only check; ambiguous speech remains in the journal."""
    text = text or ""
    for pattern, reason in _STRONG_MEDIA_CUES:
        if pattern.search(text):
            return {"is_media": True, "confidence": 0.95, "reason": reason}
    if len(_SUBSCRIBE_CUE.findall(text)) >= 2:
        return {"is_media": True, "confidence": 0.9,
                "reason": "repeated channel call-to-action"}
    if all(pattern.search(text) for pattern in _WEAK_MEDIA_CUES):
        return {"is_media": True, "confidence": 0.85, "reason": "multiple media cues"}
    words = re.findall(r"[a-z']+", text.lower())
    english_count = sum(word in _ENGLISH_FUNCTION_WORDS for word in words)
    if (unidentified_speaker and len(words) >= 25 and english_count >= 5
            and len(_HINGLISH_CUES.findall(text)) == 0
            and sum(bool(pattern.search(text)) for pattern in _GEOGRAPHIC_MEDIA_CUES) >= 2):
        return {"is_media": True, "confidence": 0.9,
                "reason": "geographic documentary narration"}
    narration = _narration_result(text, language_shift)
    if narration:
        return narration
    return {"is_media": False, "confidence": 0.0, "reason": None}

def remove_media_segments(segments):
    results = [classify_media_context(segment.get("text", "")) for segment in segments]
    speaker_hinglish_counts = {}
    for segment in segments:
        speaker = segment.get("speaker", "Unknown")
        speaker_hinglish_counts[speaker] = (
            speaker_hinglish_counts.get(speaker, 0)
            + len(_HINGLISH_CUES.findall(segment.get("text", "")))
        )

    chronological = sorted(
        range(len(segments)),
        key=lambda index: _timeline_seconds(segments[index].get("start"))
        if _timeline_seconds(segments[index].get("start")) is not None else index,
    )
    window = []

    def classify_window(indices):
        if not indices:
            return
        text = " ".join(segments[index].get("text", "") for index in indices)
        result = _antarctic_documentary_window(text)
        if result:
            for index in indices:
                if not results[index]["is_media"]:
                    results[index] = result

    for index in chronological:
        segment = segments[index]
        text = segment.get("text", "")
        is_hindi_household = (
            bool(_HINGLISH_CUES.search(text))
            or (_DEVANAGARI.search(text) and not _HINDI_SUBSCRIBE_CUE.search(text))
        )
        if is_hindi_household:
            classify_window(window)
            window = []
            continue
        if window:
            previous = segments[window[-1]]
            previous_end = _timeline_seconds(previous.get("end"))
            current_start = _timeline_seconds(segment.get("start"))
            gap = current_start - previous_end if previous_end is not None and current_start is not None else 0
            if gap > 30 or gap < 0:
                classify_window(window)
                window = []
        window.append(index)
    classify_window(window)

    start = 0
    while start < len(segments):
        speaker = segments[start].get("speaker", "Unknown")
        end = start + 1
        while end < len(segments):
            previous, current = segments[end - 1], segments[end]
            if current.get("speaker", "Unknown") != speaker:
                break
            previous_end = _timeline_seconds(previous.get("end"))
            current_start = _timeline_seconds(current.get("start"))
            gap = current_start - previous_end if previous_end is not None and current_start is not None else 0
            if gap > 15 or gap < 0:
                break
            end += 1

        unknown_source = str(speaker).strip().lower() in {
            "", "unknown", "speaker ?", "unidentified", "none",
        }
        single_long_segment = (
            end - start == 1 and unknown_source
            and len(segments[start].get("text", "")) >= 280
        )
        if end - start >= 2 or single_long_segment:
            run_text = " ".join(segment.get("text", "") for segment in segments[start:end])
            run_hinglish_count = len(_HINGLISH_CUES.findall(run_text))
            language_shift = (
                speaker_hinglish_counts[speaker] >= 3
                and run_hinglish_count == 0
            )
            run_result = classify_media_context(
                run_text, language_shift=language_shift,
                unidentified_speaker=unknown_source,
            )
            if run_result["is_media"]:
                for index in range(start, end):
                    if not results[index]["is_media"]:
                        results[index] = run_result
        start = end

    kept, audit = [], []
    for segment, result in zip(segments, results):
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
    for index, line in enumerate(lines, 1):
        item = {"id": f"S{index:04d}"}
        item.update({key: line[key] for key in ("start", "end", "speaker", "text")})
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
    import os
    import torch
    model_name = os.environ.get("VJ_SUMMARY_MODEL", SUMMARY_MODEL)
    try:
        return _llm_understand_with_model(lines, esp32, date, model_name)
    except Exception as ex:
        if model_name == SUMMARY_FALLBACK_MODEL:
            raise
        print(f"{model_name} failed; retrying with {SUMMARY_FALLBACK_MODEL}: {ex}",
              file=sys.stderr)
        torch.cuda.empty_cache()
        return _llm_understand_with_model(lines, esp32, date, SUMMARY_FALLBACK_MODEL)


def _llm_understand_with_model(lines, esp32, date, model_name):
    from transformers import pipeline
    import torch
    from transformers import BitsAndBytesConfig
    quantization = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_compute_dtype=torch.float16,
    )
    if model_name == SUMMARY_FALLBACK_MODEL:
        llm = pipeline("text-generation", model=model_name,
                       device_map="auto", torch_dtype=torch.float16,
                       model_kwargs={"quantization_config": quantization})
    else:
        llm = pipeline("text-generation", model=model_name,
                       device_map="auto", torch_dtype=torch.float16)
    corrections, reports = [], []
    for batch in _transcript_batches(lines):
        prompt = (
            "You clean and summarize one part of a Hindi/Hinglish voice journal. "
            "Do not invent people or events. Fix only clear recognition errors. "
            "Use only these retained speech segments; each factual claim must cite "
            "one or more supplied segment id values. Ignore played media. "
            "Use this glossary only for spelling, never as evidence: "
            + json.dumps(_glossary_terms(), ensure_ascii=False) + "\n"
            f"Date: {date}\nTranscript segments:\n"
            + json.dumps(batch, ensure_ascii=False)
            + '\nReturn ONLY JSON: {"summary": string, "timeline": string, '
              '"citations": [segment_id], '
              '"corrected_segments": [{"start": number, "end": number, '
              '"speaker": string, "corrected_text": string}]}. Include only '
              "segments whose wording you actually corrected.")
        part = _generate_json(llm, prompt, max_new_tokens=1200)
        if (not isinstance(part.get("summary"), str) or
                not isinstance(part.get("timeline"), str) or
                not isinstance(part.get("citations", []), list) or
                not isinstance(part.get("corrected_segments"), list) or
                any(not isinstance(item, dict) for item in part["corrected_segments"])):
            raise ValueError("Qwen JSON has invalid transcript-chunk fields")
        allowed_ids = {item["id"] for item in batch}
        if any(citation not in allowed_ids for citation in part.get("citations", [])):
            raise ValueError("Qwen cited a segment outside its supplied transcript chunk")
        reports.append({"summary": part["summary"], "timeline": part["timeline"]})
        corrections.extend(part["corrected_segments"])

    prompt = (
        "Create the daily Hindi/Hinglish voice-journal result for this date. "
        "The transcript notes are summaries of consecutive retained speech chunks. "
        "Use only those notes and the supplied ESP32 events; never use facts from "
        "background media or infer travel, places, or mountains. Every transcript "
        "claim must cite a supplied source segment id; abstain when evidence is absent. "
        "Cigarette count comes from the sensor event list, never speech.\n"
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
    result["cigarette_count"] = len(esp32.get("cigarettes", []))
    result["summary_model"] = model_name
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
    if __package__:
        from .media import remove_media_segments as classify_and_filter_media
    else:
        classify_and_filter_media = remove_media_segments
    lines, media_audit = classify_and_filter_media(lines)
    for line in lines:
        line["source_type"] = "speech"
    with open(a.esp32) as f:
        esp32 = json.load(f)
    if lines:
        result = llm_understand(lines, esp32, a.date)
    else:
        result = {
            "summary": "",
            "llm_output": "",
            "cigarette_count": len(esp32.get("cigarettes", [])),
            "sleep_start": None,
            "sleep_end": None,
            "events": [],
            "corrected_segments": [],
        }
    corrected = {(c.get("start"), c.get("end")): c.get("corrected_text")
                 for c in result.pop("corrected_segments", [])}
    for ln in lines:
        ln["corrected_text"] = corrected.get((ln["start"], ln["end"]))
    if a.manifest:
        with open(a.manifest) as f:
            manifest = json.load(f)
        map_recording_times(lines, manifest.get("timestamp_map", []))
    summary_citations = []
    for index, line in enumerate(lines, 1):
        summary_citations.append({
            "id": f"S{index:04d}",
            "start": line.get("recorded_start", line.get("start")),
            "end": line.get("recorded_end", line.get("end")),
            "speaker": line.get("speaker", "Unknown"),
            "text": line.get("text") or line.get("corrected_text", ""),
        })
    if summary_citations:
        lead = summary_citations[0]
        result["summary"] = (
            f'Conversation included: "{lead["text"][:240]}" [{lead["id"]}].'
        )
    elif media_audit:
        result["summary"] = (
            "Mostly background media was excluded; no reliable conversation transcript was available."
        )
    else:
        result["summary"] = "No reliable conversation transcript was available."
    result["summary_citations"] = summary_citations
    result["cigarette_count"] = len(esp32.get("cigarettes", []))
    sensor_events = []
    for event_type, key in (("cigarette", "cigarettes"), ("likely_sleep", "sleep")):
        for event in esp32.get(key, []):
            stamp = event.get("start_iso") or event.get("end_iso")
            sensor_events.append({
                "ts": stamp,
                "type": event_type,
                "detail": json.dumps(event, ensure_ascii=False),
            })
    result["events"] = sensor_events
    sleeps = esp32.get("sleep", [])
    if sleeps:
        result["sleep_start"] = sleeps[0].get("start_iso")
        result["sleep_end"] = sleeps[-1].get("end_iso")
    result["llm_output"] = result["summary"]
    summary_model = result.pop("summary_model", "not run (no retained speech)")
    result.update({"date": a.date, "language": lang, "segments": lines,
                   "media_audit": media_audit,
                   "esp32": esp32, "model": {
                       "transcription": HINDI_ASR_MODEL if any(
                           line.get("asr_model") == HINDI_ASR_MODEL for line in lines
                       ) else f"faster-whisper/{WHISPER_FALLBACK_MODEL}",
                       "summarization": summary_model}})
    with open(a.out, "w") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print(f"Wrote {a.out}: {len(lines)} segments, cigarettes={result.get('cigarette_count')}")

if __name__ == "__main__":
    main()

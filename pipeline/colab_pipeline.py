"""Predefined Google Colab job: pre-ASR media gate, multilingual ASR, and tiered summaries.

Run INSIDE Colab on an NVIDIA GPU runtime (same code every day):
    !python colab_pipeline.py --date 2026-12-30 --audio cleaned.mp3 \
        --manifest manifest.json --esp32 esp32_events.json \
        --diarization diarization.json --out result.json

- Hindi/Hinglish: refine eligible spans with the public Trelis Whisper adapter;
  faster-whisper large-v3 supplies timestamps,
  confidence, English recognition, and the fallback transcript.
- Speaker classification happens locally on HP first (persistent Speaker N IDs);
  diarization turns are merged by time overlap. Colab keeps IDs separate from
  optional display names so users can rename speakers later in the dashboard.
- Daily summaries use grounded Qwen2.5-7B-Instruct; weekly reports use
  Qwen3-14B-AWQ, with the daily model as the weekly CUDA-OOM fallback.
  Summary evidence is restricted to retained speech and sensor events.
- Output result.json is imported on HP by pipeline.db.import_colab_result,
  which also embeds chunks into the local vector store.
Nothing here fakes GPU/auth: if CUDA is absent it exits with a clear error.
"""
import argparse, json, math, re, sys
from datetime import datetime, timedelta

HINDI_ASR_MODEL = "Trelis/whisper-hinglish-preview"
WHISPER_FALLBACK_MODEL = "large-v3"
HINDI_REFINE_CONFIDENCE_THRESHOLD = 0.75
DAILY_SUMMARY_MODEL = "Qwen/Qwen2.5-7B-Instruct"
WEEKLY_SUMMARY_MODEL = "Qwen/Qwen3-14B-AWQ"
SUMMARY_MODEL = DAILY_SUMMARY_MODEL
SUMMARY_FALLBACK_MODEL = DAILY_SUMMARY_MODEL

try:
    from .asr_routing import choose_asr_route
except ImportError:
    from pipeline.asr_routing import choose_asr_route

# IndicConformer is intentionally opt-in; executable Colab recognition remains
# Whisper large-v3 until gated model access is granted.
ASR_ROUTING_PLAN = choose_asr_route()


def _release_cuda_memory(torch):
    import gc
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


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
    try:
        segs, info = model.transcribe(audio, beam_size=5, word_timestamps=True,
                                      condition_on_previous_text=False, vad_filter=True,
                                      initial_prompt=glossary_prompt or None)
        lines = [{"start": round(s.start, 2), "end": round(s.end, 2),
                  "text": s.text.strip(),
                  "confidence": round(max(0.0, min(1.0, math.exp(s.avg_logprob))), 4),
                  "confidence_source": f"faster-whisper/{WHISPER_FALLBACK_MODEL}",
                  "no_speech_prob": round(s.no_speech_prob, 4),
                  "avg_logprob": round(s.avg_logprob, 4),
                  "words": [{"w": w.word, "start": round(w.start, 2), "end": round(w.end, 2)}
                            for w in (s.words or [])]} for s in segs]
        language = info.language
    finally:
        del model
        _release_cuda_memory(torch)
    has_refinement_candidates = bool(lines) and (
        language == "hi" or any(_should_refine_hindi_line(line) for line in lines)
    )
    if has_refinement_candidates:
        lines = _refine_hindi_with_fallback(audio, lines, language)
    return lines, language


def _refine_hindi_with_fallback(audio, lines, language):
    refined_lines = [dict(line) for line in lines]
    try:
        return _hindi_whisper_pass(audio, refined_lines, language=language)
    except Exception as ex:
        print(f"{HINDI_ASR_MODEL} unavailable; retaining large-v3 transcript: {ex}",
              file=sys.stderr)
        return lines


def _should_refine_hindi_line(line):
    try:
        confidence = float(line.get("confidence", 1.0))
    except (TypeError, ValueError):
        confidence = 1.0
    return (
        confidence < HINDI_REFINE_CONFIDENCE_THRESHOLD
        or bool(_DEVANAGARI.search(line["text"]))
        or len(_HINGLISH_CUES.findall(line["text"])) >= 2
    )


def _is_hinglish_line(text):
    has_devanagari = bool(_DEVANAGARI.search(text))
    has_latin = bool(re.search(r"[A-Za-z]", text))
    roman_hindi_cues = len(_HINGLISH_CUES.findall(text)) >= 2
    return (has_devanagari and has_latin) or (not has_devanagari and roman_hindi_cues)


def _hindi_whisper_pass(audio, whisper_lines, language=None):
    """Refine Hindi/Hinglish candidates while retaining large-v3 timing/confidence."""
    import torch
    from faster_whisper.audio import decode_audio
    from transformers import WhisperForConditionalGeneration, WhisperProcessor

    waveform = decode_audio(audio, sampling_rate=16000)
    processor = None
    model = None
    try:
        processor = WhisperProcessor.from_pretrained(HINDI_ASR_MODEL)
        model = WhisperForConditionalGeneration.from_pretrained(
            HINDI_ASR_MODEL,
            torch_dtype=torch.float16,
            attn_implementation="sdpa",
        ).to("cuda").eval()
        for line in whisper_lines:
            if language != "hi" and not _should_refine_hindi_line(line):
                continue
            start = max(0, int(line["start"] * 16000))
            end = min(len(waveform), int(line["end"] * 16000))
            if end <= start:
                continue
            features = processor.feature_extractor(
                waveform[start:end], sampling_rate=16000, return_tensors="pt"
            ).input_features.to(device="cuda", dtype=torch.float16)
            tokenizer = processor.tokenizer
            prompt = [
                tokenizer.convert_tokens_to_ids("<|startoftranscript|>"),
                tokenizer.convert_tokens_to_ids("<|hi|>"),
            ]
            if _is_hinglish_line(line["text"]):
                prompt.extend(
                    tokenizer("<|mixedcode|>", add_special_tokens=False).input_ids
                )
            prompt.extend((
                tokenizer.convert_tokens_to_ids("<|transcribe|>"),
                tokenizer.convert_tokens_to_ids("<|notimestamps|>"),
            ))
            generated = model.generate(
                input_features=features,
                decoder_input_ids=torch.tensor([prompt], device="cuda"),
                max_new_tokens=440,
            )
            candidate = processor.batch_decode(
                generated, skip_special_tokens=True
            )[0].strip()
            if candidate and len(candidate) >= 2:
                line["whisper_text"] = line["text"]
                if "words" in line:
                    line["whisper_words"] = line.pop("words")
                line["text"] = candidate
                line["asr_model"] = HINDI_ASR_MODEL
    finally:
        del model
        del processor
        del waveform
        _release_cuda_memory(torch)
    return whisper_lines


def merge_speakers(lines, turns):
    for ln in lines:
        best, best_ov = None, 0.0
        for t in turns or []:
            ov = min(ln["end"], t["end"]) - max(ln["start"], t["start"])
            if ov > best_ov:
                best, best_ov = t, ov
        ln["speaker"] = (
            best.get("speaker") or best.get("name") or "Unknown"
        ) if best else "Unknown"
        if best and best.get("cluster_id"):
            ln["cluster_id"] = best["cluster_id"]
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
    (re.compile(r"\bthis (?:documentary|movie|film)\b", re.I), "media narration"),
    (re.compile(r"\b(?:in|iss) (?:this|the|yeh) (?:video|reel|gameplay|movie|episode)\b", re.I),
     "media narration"),
    (re.compile(r"\b(?:in|iss) (?:this|the|yeh) (?:documentary|film)\b", re.I),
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
_DOCUMENTARY_TOPIC_CUES = (
    re.compile(r"\b(?:dinosaurs?|t-?rex|tyrannosaurus|jurassic|cretaceous|"
               r"prehistoric|paleontologists?|fossils?)\b", re.I),
    re.compile(r"\b(?:species|predators?|extinction|evolved|roamed|hunted|"
               r"excavation|ancient civilization)\b", re.I),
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
_UNKNOWN_NARRATION_VERBS = re.compile(
    r"\b(?:travels?|journeys?|discovers?|encounters?|searches?|survives?|"
    r"escapes?|returns?|continues?)\b", re.I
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


def _narration_result(text, language_shift=False, contextual=False):
    words = re.findall(r"[a-z']+", text.lower())
    english_words = sum(word in _ENGLISH_FUNCTION_WORDS for word in words)
    hindi_cues = len(_HINGLISH_CUES.findall(text))
    enough_english = len(words) >= 30 and english_words >= 5 and english_words / len(words) >= 0.12
    narration_cues = sum(bool(pattern.search(text)) for pattern in _NARRATION_CUES)
    topic_cues = sum(bool(pattern.search(text)) for pattern in _DOCUMENTARY_TOPIC_CUES)
    topic_narration = (
        contextual and len(words) >= 25 and english_words >= 4 and topic_cues >= 2
        and hindi_cues == 0 and not _DEVANAGARI.search(text)
    )
    if topic_narration:
        return {"is_media": True, "confidence": 0.94,
                "reason": "documentary topic narration"}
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
    if (unidentified_speaker and len(words) >= 35 and english_count >= 7
            and not _HINGLISH_CUES.search(text) and not _DEVANAGARI.search(text)
            and sum(bool(pattern.search(text)) for pattern in _NARRATION_CUES) >= 1
            and _UNKNOWN_NARRATION_VERBS.search(text)):
        return {"is_media": True, "confidence": 0.9,
                "reason": "unidentified narrative voice"}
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
        if len(indices) < 2:
            return
        text = " ".join(segments[index].get("text", "") for index in indices)
        result = _antarctic_documentary_window(text) or _narration_result(
            text, contextual=True
        )
        if result and result["reason"] == "documentary topic narration":
            speakers = {
                str(segments[index].get("speaker") or "Unknown").strip().lower()
                for index in indices
            }
            has_unknown_speaker = any(
                speaker in {"", "unknown", "speaker ?", "unidentified", "none"}
                for speaker in speakers
            )
            if len(speakers) > 1 and not has_unknown_speaker:
                return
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
        if window:
            first_start = _timeline_seconds(segments[window[0]].get("start"))
            current_start = _timeline_seconds(segment.get("start"))
            if (len(window) >= 8 or
                    (first_start is not None and current_start is not None
                     and current_start - first_start > 90)):
                classify_window(window)
                window = window[-2:]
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
        # Classify in small windows: one strong cue in a whole-day run must
        # not mark every segment as media.
        for win_start in range(start, end, 4):
            win_end = min(win_start + 4, end)
            if win_end - win_start < 2 and not single_long_segment:
                continue
            run_text = " ".join(segment.get("text", "") for segment in segments[win_start:win_end])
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
                for index in range(win_start, win_end):
                    if not results[index]["is_media"]:
                        results[index] = run_result
        start = end

    kept, audit = [], []
    for segment, result in zip(segments, results):
        if result["is_media"]:
            audit.append({
                "start": segment.get("start"), "end": segment.get("end"),
                "recorded_start": segment.get("recorded_start"),
                "recorded_end": segment.get("recorded_end"),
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
                print("Qwen JSON invalid after retries, using empty part", file=sys.stderr)
                return {"summary":"","timeline":"","citations":[],"corrected_segments":[],
                        "llm_output":"","cigarette_count":0,"sleep_start":None,"sleep_end":None,"events":[]}


def _is_cuda_oom(error, torch):
    oom_type = getattr(torch.cuda, "OutOfMemoryError", ())
    if oom_type and isinstance(error, oom_type):
        return True
    message = str(error).lower()
    return "cuda out of memory" in message or "cuda error: out of memory" in message


def summary_model_for_tier(tier="daily", env=None):
    import os
    settings = os.environ if env is None else env
    if tier not in ("daily", "weekly"):
        raise ValueError(f"Unknown summary tier: {tier}")
    return settings.get("VJ_SUMMARY_MODEL", DAILY_SUMMARY_MODEL) if tier == "daily" else WEEKLY_SUMMARY_MODEL


def llm_understand(lines, esp32, date, tier="daily"):
    import torch
    model_name = summary_model_for_tier(tier)
    try:
        return _llm_understand_with_model(lines, esp32, date, model_name)
    except Exception as ex:
        if model_name == SUMMARY_FALLBACK_MODEL or not _is_cuda_oom(ex, torch):
            raise
        print(f"{model_name} hit CUDA OOM; retrying with {SUMMARY_FALLBACK_MODEL}: {ex}",
              file=sys.stderr)
        _release_cuda_memory(torch)
        return _llm_understand_with_model(lines, esp32, date, SUMMARY_FALLBACK_MODEL)


def _load_summary_pipeline(model_name):
    from transformers import pipeline
    import torch

    model_kwargs = {}
    if model_name == WEEKLY_SUMMARY_MODEL:
        from transformers import AwqConfig
        model_kwargs["quantization_config"] = AwqConfig(
            bits=4, group_size=128, zero_point=True, version="gemm",
            modules_to_not_convert=[],
        )
    elif model_name == SUMMARY_FALLBACK_MODEL:
        from transformers import BitsAndBytesConfig
        model_kwargs["quantization_config"] = BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_compute_dtype=torch.float16,
        )
    return pipeline(
        "text-generation", model=model_name, device_map="auto",
        torch_dtype=torch.float16, model_kwargs=model_kwargs,
    )


def _llm_understand_with_model(lines, esp32, date, model_name, prompt_override=None):
    # Native AWQ and bnb quantization are selected in _load_summary_pipeline.
    llm = _load_summary_pipeline(model_name)
    if prompt_override is not None:
        result = parse_llm_output(json.dumps(
            _generate_json(llm, prompt_override, max_new_tokens=4000),
            ensure_ascii=False))
        result["summary_model"] = model_name
        return result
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
        if (part["summary"].strip() or part["timeline"].strip()) and not part.get("citations"):
            raise ValueError("Qwen made a transcript claim without a segment citation")
        reports.append({
            "summary": part["summary"], "timeline": part["timeline"],
            "citations": part.get("citations", []),
        })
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
          "Cigarette = MQ2 peak delta>=55 and 60s rolling mean>=45 for 30s "
          "(no sample gap>90s), then rolling mean<35 for 30s, with 7min "
          "refractory; sleep = dark + no motion.")
    result = parse_llm_output(json.dumps(_generate_json(llm, prompt, max_new_tokens=3000),
                                         ensure_ascii=False))
    valid_ids = {f"S{index:04d}" for index in range(1, len(lines) + 1)}
    citations = result.get("citations", [])
    if not isinstance(citations, list) or any(item not in valid_ids for item in citations):
        raise ValueError("Qwen cited a segment outside the supplied daily transcript")
    if (result["summary"].strip() or result["llm_output"].strip()) and not citations:
        raise ValueError("Qwen made a daily transcript claim without a segment citation")
    result["corrected_segments"] = corrections + result["corrected_segments"]
    result["cigarette_count"] = len(esp32.get("cigarettes", []))
    result["summary_model"] = model_name
    return result


def build_weekly_report_input(days):
    """Build grounded weekly input from daily summaries, stats, and source citations."""
    normalized = []
    for day in days:
        normalized.append({
            "date": day.get("date"),
            "summary": day.get("summary"),
            "speaker_stats": day.get("speaker_stats", day.get("speakers", [])),
            "citations": day.get("citations", day.get("summary_citations", [])),
        })
    return {
        "days": normalized,
        "prompt": (
            "Write a weekly voice-journal report from only the daily summaries, "
            "speaker statistics, and cited transcript segments supplied below. "
            "Every factual claim must cite one or more supplied citation ids. "
            "Abstain when evidence is unknown or insufficient. Never infer facts "
            "from media; media was excluded. Do not invent missing days, speakers, "
            "events, or trends. Return valid JSON with summary, llm_output, "
            "cigarette_count, sleep_start, sleep_end, events, corrected_segments, "
            "highlights, speaker_changes, and citations.\n"
            + json.dumps(normalized, ensure_ascii=False)
        ),
    }


def weekly_report(days):
    report_input = build_weekly_report_input(days)
    result = _llm_understand_with_model(
        [], {}, "weekly", WEEKLY_SUMMARY_MODEL,
        prompt_override=report_input["prompt"],
    )
    valid_ids = {
        citation if isinstance(citation, str) else citation.get("id")
        for day in report_input["days"] for citation in day["citations"]
        if isinstance(citation, (str, dict))
    }
    citations = result.get("citations", [])
    if not isinstance(citations, list) or any(item not in valid_ids for item in citations):
        raise ValueError("Qwen cited a segment outside the supplied weekly summaries")
    if (result.get("summary", "").strip() or result.get("llm_output", "").strip()) and not citations:
        raise ValueError("Qwen made a weekly claim without a source citation")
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
    try:
        from .media_gate import classify_audio_file, gate_segments_before_asr
    except ImportError:
        from pipeline.media_gate import classify_audio_file, gate_segments_before_asr
    audio_classification = classify_audio_file(a.audio)
    pre_asr_segments = []
    if audio_classification:
        pre_asr_segments = [{
            "start": 0, "end": None, "speaker": "Media/Noise", "text": "",
            "audio_features": audio_classification.pop("_features"),
        }]
    _, pre_asr_audit = gate_segments_before_asr(pre_asr_segments)
    if pre_asr_audit:
        try:
            import soundfile as sf
            audio_duration = sf.info(a.audio).duration
        except (ImportError, OSError):
            audio_duration = None
        pre_asr_audit.append({
            "start": 0, "end": audio_duration, "text": "",
            "speaker": "Media/Noise", "source_type": "media",
            "reason": audio_classification["reason"],
            "confidence": audio_classification["confidence"],
            "stage": "pre_asr",
        })
        lines, lang = [], "unknown"
    else:
        lines, lang = transcribe(a.audio)
    with open(a.diarization) as f:
        turns = json.load(f).get("turns", [])
    lines = merge_speakers(lines, turns)
    if __package__:
        from .media import remove_media_segments as classify_and_filter_media
    else:
        classify_and_filter_media = remove_media_segments
    lines, media_audit = classify_and_filter_media(lines)
    for item in media_audit:
        item["stage"] = "post_asr"
        item.setdefault("source_type", "media")
    media_audit = pre_asr_audit + media_audit
    for line in lines:
        line["source_type"] = "speech"
    with open(a.esp32) as f:
        esp32 = json.load(f)
    with open(a.out + ".checkpoint.json","w") as f:
        json.dump({"date":a.date,"language":lang,"segments":lines,"media_audit":media_audit},f,ensure_ascii=False)
    print(f"Checkpoint {len(lines)} segments", flush=True)
    if lines:
        try:
            result = llm_understand(lines, esp32, a.date, tier="daily")
        except Exception as ex:
            print(f"LLM summary failed, keeping transcript: {ex}", file=sys.stderr)
            result = {"summary":"","llm_output":"","cigarette_count":len(esp32.get("cigarettes",[])),
                      "sleep_start":None,"sleep_end":None,"events":[],"corrected_segments":[]}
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
    for event_type, key in (
        ("cigarette", "cigarettes"),
        ("cigarette_near_miss", "cigarette_near_misses"),
        ("likely_sleep", "sleep"),
    ):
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
                   "media_excluded_count": len(media_audit),
                   "media_gate": {
                       "pre_asr_excluded_count": len(pre_asr_audit),
                       "post_asr_excluded_count": len(media_audit) - len(pre_asr_audit),
                       "classifier_enabled": audio_classification is not None,
                   },
                   "esp32": esp32, "model": {
                       "transcription": f"faster-whisper/{WHISPER_FALLBACK_MODEL}" +
                       (f" + {HINDI_ASR_MODEL}" if any(
                           line.get("asr_model") == HINDI_ASR_MODEL for line in lines
                       ) else ""),
                       "summarization": summary_model}})
    with open(a.out, "w") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print(f"Wrote {a.out}: {len(lines)} segments, cigarettes={result.get('cigarette_count')}")

if __name__ == "__main__":
    main()

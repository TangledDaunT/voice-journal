"""Conservative pre-ASR audio media gate; only strong combined evidence excludes."""
import os

# Exclusion requires stronger evidence than any single class probability.
MEDIA_CLASS_THRESHOLD = 0.92
LOW_SPEECH_THRESHOLD = 0.15
FAR_ENERGY_DBFS = -38.0
STRONG_SPEECH_THRESHOLD = 0.80
ENROLLED_MATCH_THRESHOLD = 0.62


def classify_audio_features(features):
    features = features or {}
    probability = lambda key: _number(features.get(key), 0.0)
    enrolled = probability("enrolled_speaker_similarity")
    speech_value = features.get("speech_probability")
    speech = _number(speech_value, -1.0)
    rms_value = features.get("rms_dbfs")
    rms = _number(rms_value, 0.0)
    classes = ("music", "tv", "movie", "game")
    strongest_name, strongest = max(
        ((name, probability(f"{name}_probability")) for name in classes),
        key=lambda item: item[1],
    )
    media = max(probability("media_probability"), strongest)
    if enrolled >= ENROLLED_MATCH_THRESHOLD or speech >= STRONG_SPEECH_THRESHOLD:
        return _decision("keep", False, max(enrolled, speech),
                         "enrolled voice match or strong near speech", "speech")
    if (media >= MEDIA_CLASS_THRESHOLD and speech_value is not None
            and speech <= LOW_SPEECH_THRESHOLD):
        return _decision("exclude", True, media,
                         f"high {strongest_name} probability with little speech", "media")
    far_or_quiet = rms <= FAR_ENERGY_DBFS
    if (media >= MEDIA_CLASS_THRESHOLD and rms_value is not None and far_or_quiet
            and enrolled < ENROLLED_MATCH_THRESHOLD):
        return _decision("exclude", True, media,
                         "high media probability with distant/low-energy audio and no enrolled match",
                         "media")
    if media >= 0.65 or speech >= 0.45:
        return _decision("uncertain", False, max(media, speech, 0.0),
                         "audio evidence is insufficient for safe exclusion", "unknown")
    return _decision("keep", False, max(media, speech, 0.0),
                     "no strong media evidence", "speech")


def _number(value, default):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _decision(decision, is_media, confidence, reason, source_type):
    return {"decision": decision, "is_media": is_media,
            "confidence": round(max(0.0, min(1.0, confidence)), 4),
            "reason": reason, "source_type": source_type}


def gate_segments_before_asr(segments):
    kept, excluded = [], []
    for segment in segments:
        features = segment.get("audio_features")
        if not features:
            kept.append(segment)
            continue
        result = classify_audio_features(features)
        if result["decision"] == "exclude":
            excluded.append({
                **{key: segment.get(key) for key in ("start", "end", "speaker", "text")},
                "source_type": "media",
                "reason": result["reason"],
                "confidence": result["confidence"],
                "stage": "pre_asr",
            })
        else:
            kept.append(segment)
    return kept, excluded


def load_audio_event_classifier():
    """Load an already-cached Transformers classifier only when explicitly enabled."""
    model_id = os.environ.get("VJ_MEDIA_CLASSIFIER")
    if not model_id:
        return None
    try:
        import transformers
        import torch
    except ImportError:
        return None
    try:
        feature_extractor = transformers.AutoFeatureExtractor.from_pretrained(
            model_id, local_files_only=True,
        )
        model = transformers.AutoModelForAudioClassification.from_pretrained(
            model_id, local_files_only=True,
        )
        return transformers.pipeline(
            "audio-classification", model=model, feature_extractor=feature_extractor,
            device=0 if torch.cuda.is_available() else -1,
        )
    except (OSError, ValueError, TypeError, RuntimeError, AttributeError, KeyError):
        return None


def classify_audio_file(audio_path, classifier=None):
    classifier = classifier if classifier is not None else load_audio_event_classifier()
    if classifier is None:
        return None
    labels = classifier(str(audio_path))
    features = {
        "music_probability": 0.0, "tv_probability": 0.0,
        "movie_probability": 0.0, "game_probability": 0.0,
        "media_probability": 0.0,
    }
    for item in labels if isinstance(labels, list) else []:
        label = str(item.get("label", "")).lower()
        score = _number(item.get("score"), 0.0)
        if "music" in label:
            features["music_probability"] = max(features["music_probability"], score)
        if any(term in label for term in ("tv", "television", "radio")):
            features["tv_probability"] = max(features["tv_probability"], score)
        if any(term in label for term in ("movie", "film", "video")):
            features["movie_probability"] = max(features["movie_probability"], score)
        if any(term in label for term in ("game", "gameplay")):
            features["game_probability"] = max(features["game_probability"], score)
        if "speech" in label or "conversation" in label:
            features["speech_probability"] = max(
                features.get("speech_probability", 0.0), score,
            )
    features["media_probability"] = max(
        features["music_probability"], features["tv_probability"],
        features["movie_probability"], features["game_probability"],
    )
    return {**classify_audio_features(features), "_features": features}

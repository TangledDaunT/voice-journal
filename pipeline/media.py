"""Conservative source classifier for speech, music, and likely played media."""
from .colab_pipeline import classify_media_context as _classify_text
from .colab_pipeline import remove_media_segments as _remove_text_media


def classify_media_segment(segment, audio_features=None):
    if segment.get("source_type") == "media":
        return {"is_media": True, "confidence": float(segment.get("confidence") or 1.0),
                "reason": segment.get("reason") or "marked as excluded media",
                "source_type": "media"}
    text_result = _classify_text(segment.get("text", ""))
    if text_result["is_media"]:
        return {**text_result, "source_type": "media"}

    features = audio_features or segment.get("audio_features") or {}
    music = float(features.get("music_probability", 0.0) or 0.0)
    speech = float(features.get("speech_probability", 1.0) or 0.0)
    media = float(features.get("media_probability", 0.0) or 0.0)
    if music >= 0.92 and speech <= 0.15:
        return {"is_media": True, "confidence": music,
                "reason": "music-dominant audio without speech", "source_type": "media"}
    if media >= 0.97 and speech >= 0.2:
        return {"is_media": True, "confidence": media,
                "reason": "high-confidence played-media source", "source_type": "media"}
    return {"is_media": False, "confidence": 0.0, "reason": None,
            "source_type": "speech"}


def remove_media_segments(segments):
    kept, audit = _remove_text_media(segments)
    filtered = []
    for segment in kept:
        result = classify_media_segment(segment)
        if result["is_media"]:
            audit.append({
                "start": segment.get("start"), "end": segment.get("end"),
                "speaker": segment.get("speaker", "Unknown"),
                "text": segment.get("text", ""), "reason": result["reason"],
                "confidence": result["confidence"],
            })
        else:
            segment["source_type"] = result["source_type"]
            if segment.get("confidence") is None and segment.get("no_speech_prob") is not None:
                segment["confidence"] = round(1.0 - float(segment["no_speech_prob"]), 4)
            filtered.append(segment)
    return filtered, audit


classify_media_context = _classify_text

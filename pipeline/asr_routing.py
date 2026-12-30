"""Declarative Hindi/Hinglish ASR route selection."""
import os

INDIC_MODEL_DEFAULT = "ai4bharat/indic-conformer-600m-multilingual"
ORISERVE_MODEL_DEFAULT = "MSpider3/whisper-hindi2hinglish-swift-ct2"
WHISPER_MODEL = "openai/whisper-large-v3"


def choose_asr_route(language=None, code_switch_score=None, hinglish=False,
                     indic_conformer_enabled=None, env=None):
    settings = os.environ if env is None else env
    opted_in = (
        settings.get("VJ_ENABLE_INDIC_CONFORMER") == "1"
        if indic_conformer_enabled is None else bool(indic_conformer_enabled)
    )
    configured_model = settings.get("VJ_INDIC_CONFORMER_MODEL", INDIC_MODEL_DEFAULT)
    try:
        switch_score = float(code_switch_score or 0)
    except (TypeError, ValueError):
        switch_score = 0.0
    hinglish_first = bool(hinglish or switch_score >= 0.35)
    indic = {
        "name": "IndicConformer",
        "model_id": configured_model,
        "role": "Hindi primary",
        "enabled": opted_in and (language in (None, "hi")),
        "gated": True,
        "notes": "Opt-in only; requires granted model access and local Colab credentials.",
    }
    oriserve = {
        "name": "Oriserve Hindi2Hinglish",
        "model_id": settings.get("VJ_ORISERVE_MODEL", ORISERVE_MODEL_DEFAULT),
        "role": "Hinglish code-switch refinement",
        "enabled": hinglish_first or language == "hi",
        "gated": False,
        "notes": "Local CT2 or approved Apex Colab route; Roman Hinglish output.",
    }
    whisper = {
        "name": "Whisper large-v3",
        "model_id": WHISPER_MODEL,
        "role": "English/general fallback",
        "enabled": True,
        "gated": False,
        "notes": "Runnable general-purpose fallback.",
    }
    routes = [indic, oriserve, whisper]
    if hinglish_first:
        routes.remove(oriserve)
        routes.insert(0, oriserve)
    return routes

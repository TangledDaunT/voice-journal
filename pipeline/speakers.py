"""Persistent speaker registry: embeddings survive across days, naming later sticks."""
import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .config import DATA, REGISTRY

REGISTRY_VERSION = 2
MIN_PROVISIONAL_SECONDS = 60.0
MATCH_THRESHOLD = 0.72
MATCH_MARGIN = 0.08


def _empty_registry():
    return {"schema_version": REGISTRY_VERSION, "speakers": []}


def cosine_similarity(left, right):
    left = np.asarray(left, dtype=np.float64)
    right = np.asarray(right, dtype=np.float64)
    denominator = np.linalg.norm(left) * np.linalg.norm(right)
    if denominator <= 1e-12:
        return -1.0
    return float(np.dot(left, right) / denominator)


def merge_cluster_ids(embeddings, durations, threshold=0.72,
                      min_cluster_seconds=2.0, max_speakers=4):
    """Map over-fragmented diarization clusters to stable, substantial clusters."""
    ranked = sorted(
        (cluster for cluster in embeddings if cluster in durations),
        key=lambda cluster: (-durations[cluster], str(cluster)),
    )
    representatives = []
    merged = {}
    for cluster in ranked:
        vector = embeddings[cluster]
        nearest = max(
            ((cosine_similarity(vector, embeddings[rep]), rep)
             for rep in representatives),
            default=(-1.0, None),
        )
        is_small = durations[cluster] < min_cluster_seconds
        if nearest[1] is not None and (nearest[0] >= threshold or is_small):
            merged[cluster] = nearest[1] if nearest[0] >= threshold else None
        elif len(representatives) < max_speakers and not is_small:
            representatives.append(cluster)
            merged[cluster] = cluster
        else:
            merged[cluster] = None
    return merged


def _atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(value, output, ensure_ascii=False, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def _quarantine_legacy(path):
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    destination = path.with_name(f"{path.name}.quarantine-{timestamp}")
    os.replace(path, destination)
    return destination


def load():
    path = Path(REGISTRY)
    if not path.exists():
        return _empty_registry()
    try:
        registry = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Cannot read speaker registry {path}: {error}") from error
    if (not isinstance(registry, dict)
            or registry.get("schema_version") != REGISTRY_VERSION
            or not isinstance(registry.get("speakers"), list)):
        _quarantine_legacy(path)
        return _empty_registry()
    return registry


def save(registry):
    if not isinstance(registry, dict) or not isinstance(registry.get("speakers"), list):
        raise ValueError("speaker registry must contain a speakers list")
    value = {**registry, "schema_version": REGISTRY_VERSION}
    _atomic_json(REGISTRY, value)


def _unit_vector(embedding):
    vector = np.asarray(embedding, dtype=np.float64).reshape(-1)
    norm = float(np.linalg.norm(vector))
    if not vector.size or not np.isfinite(norm) or norm <= 1e-12:
        raise ValueError("embedding must be a non-zero finite vector")
    return vector / norm


def match_or_add(embedding, threshold=MATCH_THRESHOLD, duration_seconds=0,
                 source_hash=None, margin=MATCH_MARGIN):
    """Match or provision a guest only after enough retained speech is available."""
    vector = _unit_vector(embedding)
    duration_seconds = float(duration_seconds)
    if not np.isfinite(duration_seconds) or duration_seconds < MIN_PROVISIONAL_SECONDS:
        return None
    if not source_hash:
        source_hash = hashlib.sha256(
            vector.astype("<f8").tobytes()
        ).hexdigest()

    registry = load()
    for speaker in registry["speakers"]:
        if source_hash in speaker.get("source_hashes", []):
            return (speaker["id"], speaker.get("name") or speaker["id"],
                    float(speaker.get(
                        "match_similarity",
                        cosine_similarity(vector, speaker["embedding"]),
                    )))

    candidates = sorted(
        ((cosine_similarity(vector, speaker["embedding"]), speaker)
         for speaker in registry["speakers"]),
        key=lambda item: (-item[0], item[1]["id"]),
    )
    if candidates:
        best_score, best = candidates[0]
        second_score = candidates[1][0] if len(candidates) > 1 else -1.0
        if best_score >= threshold:
            if best_score - second_score < margin:
                return None
            count = max(1, int(best.get("samples", 1)))
            average = _unit_vector(
                np.asarray(best["embedding"], dtype=np.float64) * count + vector
            )
            best["embedding"] = average.tolist()
            best["samples"] = count + 1
            best["speaking_seconds"] = float(best.get("speaking_seconds", 0)) + duration_seconds
            best.setdefault("source_hashes", []).append(source_hash)
            best["match_similarity"] = float(best_score)
            save(registry)
            return best["id"], best.get("name") or best["id"], best_score

    if candidates and candidates[0][0] >= threshold - margin:
        return None
    number = len(registry["speakers"]) + 1
    speaker_id = f"guest-{number:03d}"
    record = {
        "id": speaker_id,
        "name": f"Guest {number}",
        "role": "guest",
        "embedding": vector.tolist(),
        "samples": 1,
        "speaking_seconds": duration_seconds,
        "source_hashes": [source_hash],
        "match_similarity": candidates[0][0] if candidates else -1.0,
    }
    registry["speakers"].append(record)
    save(registry)
    return speaker_id, record["name"], candidates[0][0] if candidates else -1.0


def save_cluster_profiles(date, profiles, root=None):
    """Keep biometric cluster vectors on-device, outside the Colab bundle."""
    path = Path(root or DATA / "speaker-clusters") / f"{date}.json"
    _atomic_json(path, profiles)
    return path


def load_cluster_profiles(date, root=None):
    path = Path(root or DATA / "speaker-clusters") / f"{date}.json"
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Cannot read local speaker profiles {path}: {error}") from error
    if not isinstance(value, dict):
        raise ValueError(f"Invalid local speaker profiles: {path}")
    return value
def name_speaker(speaker_id,name):
    r=load()
    for s in r["speakers"]:
        if s["id"]==speaker_id or s.get("name")==speaker_id: s["name"]=name
    save(r); return r

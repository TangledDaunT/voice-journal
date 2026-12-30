"""Deterministic enrollment-aware two-speaker prior."""
import hashlib
import json

from .speakers import cosine_similarity

ENROLLED_THRESHOLD = 0.62
DUPLICATE_THRESHOLD = 0.72
SUBSTANTIAL_SECONDS = 20.0
GUEST_SECONDS = 60.0
MATCH_MARGIN = 0.08
MIN_MAIN_SECONDS = 20.0


def assign_clusters(embeddings, durations, enrolled, threshold=ENROLLED_THRESHOLD):
    assignments = {}
    unmatched = []
    for cluster in sorted(embeddings, key=lambda item: (-durations.get(item, 0), str(item))):
        best = max(
            ((cosine_similarity(embeddings[cluster], item["embedding"]), item["name"])
             for item in enrolled),
            default=(-1.0, None),
        )
        if best[1] is not None and best[0] >= threshold:
            assignments[cluster] = {
                "speaker": best[1], "name": best[1], "kind": "enrolled",
                "match_similarity": round(float(best[0]), 3),
            }
        else:
            unmatched.append(cluster)

    groups = []
    for cluster in unmatched:
        vector = embeddings[cluster]
        nearest = max(
            ((cosine_similarity(vector, group["centroid"]), index)
             for index, group in enumerate(groups)),
            default=(-1.0, None),
        )
        if nearest[1] is not None and nearest[0] >= DUPLICATE_THRESHOLD:
            group = groups[nearest[1]]
            duration = max(0.0, float(durations.get(cluster, 0)))
            total = group["duration"] + duration
            group["centroid"] = [
                (left * group["duration"] + right * duration) / total
                for left, right in zip(group["centroid"], vector)
            ] if total else group["centroid"]
            group["duration"] = total
            group["members"].append(cluster)
            group["similarities"].append(nearest[0])
        else:
            groups.append({
                "members": [cluster],
                "centroid": list(vector),
                "duration": max(0.0, float(durations.get(cluster, 0))),
                "similarities": [],
            })

    groups.sort(key=lambda group: (-group["duration"], str(group["members"][0])))
    real_slots = max(0, 2 - len({value["speaker"] for value in assignments.values()}))
    slot_number = len({value["speaker"] for value in assignments.values()})
    guest_number = 0
    for group in groups:
        duration = group["duration"]
        if duration < SUBSTANTIAL_SECONDS:
            kind, speaker, name = "media_noise", "Media/Noise", "Media/Noise"
            similarity = None
        elif real_slots and duration >= SUBSTANTIAL_SECONDS:
            slot_number += 1
            speaker = name = f"Speaker {slot_number}"
            kind, similarity = "unknown", None
            real_slots -= 1
        elif duration >= GUEST_SECONDS:
            guest_number += 1
            speaker = name = f"Guest {guest_number}"
            kind, similarity = "guest", None
        else:
            speaker = name = "Unknown"
            kind, similarity = "unknown", None
        for cluster in group["members"]:
            assignments[cluster] = {
                "speaker": speaker, "name": name, "kind": kind,
                "match_similarity": round(max(group["similarities"]), 3)
                if group["similarities"] else similarity,
            }
    return assignments


def identify_after_media(segments, profiles, enrolled, source_id):
    """Resolve clusters using retained transcript duration only, after media filtering."""
    from .enrollment import EXPECTED_PEOPLE, TARGET_SECONDS
    from .speakers import match_or_add

    if any(
        isinstance(profile, dict) and profile.get("audio_path")
        for profile in profiles.values()
    ):
        from .diarize import profiles_after_media
        profiles = profiles_after_media(segments, profiles)

    durations = {}
    for segment in segments:
        cluster = segment.get("cluster_id")
        if not cluster:
            continue
        try:
            duration = max(0.0, float(segment["end"]) - float(segment["start"]))
        except (KeyError, TypeError, ValueError):
            duration = 0.0
        durations[cluster] = durations.get(cluster, 0.0) + duration

    enrolled_by_name = {
        person.get("name"): person for person in enrolled
        if person.get("name") in EXPECTED_PEOPLE
    }
    mains_calibrated = all(
        name in enrolled_by_name
        and float(enrolled_by_name[name].get("enrolled_seconds", 0)) >= TARGET_SECONDS
        for name in EXPECTED_PEOPLE
    )
    assignments = {}
    for cluster, duration in sorted(durations.items()):
        profile = profiles.get(cluster)
        if not isinstance(profile, dict) or not profile.get("embedding"):
            continue
        if mains_calibrated and duration >= MIN_MAIN_SECONDS:
            candidates = sorted(
                ((cosine_similarity(profile["embedding"], enrolled_by_name[name]["embedding"]),
                  name)
                 for name in EXPECTED_PEOPLE),
                key=lambda item: (-item[0], item[1]),
            )
            best, second = candidates
            if best[0] >= ENROLLED_THRESHOLD and best[0] - second[0] >= MATCH_MARGIN:
                assignments[cluster] = {
                    "speaker": best[1], "name": best[1], "role": "enrolled_main",
                    "match_similarity": round(float(best[0]), 3),
                }
                continue
        if duration < GUEST_SECONDS:
            continue
        source = json.dumps(
            [profile.get("source_hash", source_id), cluster],
            separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
        guest = match_or_add(
            profile["embedding"], duration_seconds=duration,
            source_hash=hashlib.sha256(source).hexdigest(),
        )
        if guest is not None:
            speaker_id, name, similarity = guest
            assignments[cluster] = {
                "speaker": speaker_id, "name": name, "role": "guest",
                "match_similarity": round(float(similarity), 3),
            }

    for segment in segments:
        assignment = assignments.get(segment.get("cluster_id"))
        if assignment:
            segment["speaker"] = assignment["speaker"]
            segment["speaker_name"] = assignment["name"]
            segment["speaker_role"] = assignment["role"]
    return assignments

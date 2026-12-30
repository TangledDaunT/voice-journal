"""Deterministic enrollment-aware two-speaker prior."""
from .speakers import cosine_similarity

ENROLLED_THRESHOLD = 0.62
DUPLICATE_THRESHOLD = 0.72
SUBSTANTIAL_SECONDS = 20.0
GUEST_SECONDS = 60.0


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

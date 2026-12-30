"""Persistent speaker registry: embeddings survive across days, naming later sticks."""
import json
import numpy as np
from .config import REGISTRY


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


def load():
    return json.loads(REGISTRY.read_text()) if REGISTRY.exists() else {"speakers":[]}
def save(r): REGISTRY.write_text(json.dumps(r,indent=1))
def match_or_add(embedding,threshold=0.55):
    """Cosine match against known voices; else create Speaker N. Returns (id,name,sim)."""
    e=np.array(embedding,dtype=np.float64); e/= (np.linalg.norm(e)+1e-9)
    r=load(); best=None; best_sim=-1
    for s in r["speakers"]:
        c=np.array(s["embedding"]); sim=cosine_similarity(e,c)
        if sim>best_sim: best,best_sim=s,sim
    if best is not None and best_sim>=threshold:
        # running-average update keeps identity stable as more speech arrives
        n=best.get("samples",1); c=np.array(best["embedding"])
        c=(c*n+e)/(n+1); best["embedding"]=(c/(np.linalg.norm(c)+1e-9)).tolist(); best["samples"]=n+1
        save(r); return best["id"],best.get("name") or best["id"],best_sim
    sid=f"Speaker {len(r['speakers'])+1}"
    r["speakers"].append({"id":sid,"name":None,"embedding":e.tolist(),"samples":1}); save(r)
    return sid,sid,best_sim
def name_speaker(speaker_id,name):
    r=load()
    for s in r["speakers"]:
        if s["id"]==speaker_id or s.get("name")==speaker_id: s["name"]=name
    save(r); return r

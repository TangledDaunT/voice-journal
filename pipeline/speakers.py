"""Persistent speaker registry: embeddings survive across days, naming later sticks."""
import json
import numpy as np
from .config import REGISTRY
def load():
    return json.loads(REGISTRY.read_text()) if REGISTRY.exists() else {"speakers":[]}
def save(r): REGISTRY.write_text(json.dumps(r,indent=1))
def match_or_add(embedding,threshold=0.55):
    """Cosine match against known voices; else create Speaker N. Returns (id,name,sim)."""
    e=np.array(embedding,dtype=np.float64); e/= (np.linalg.norm(e)+1e-9)
    r=load(); best=None; best_sim=-1
    for s in r["speakers"]:
        c=np.array(s["embedding"]); sim=float(e@c/(np.linalg.norm(c)+1e-9))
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

"""Transcript embeddings + local vector search.

Uses a small sentence-transformers model when available (Colab or HP venv),
otherwise a deterministic hashing embedding so search still works offline on
the i3. Vectors are stored in SQLite (pipeline.db embeddings table); cosine
search is exact and fine at journal scale (thousands of chunks).
"""
import hashlib, json, math, re
DIM = 384
MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
_model = None

def _hash_embed(text):
    vec = [0.0] * DIM
    for tok in re.findall(r"[\w']+", text.lower()):
        h = int(hashlib.md5(tok.encode()).hexdigest(), 16)
        vec[h % DIM] += 1.0 if (h >> 8) % 2 else -1.0
    n = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / n for v in vec]

def embed(text):
    global _model
    try:
        if _model is None:
            from sentence_transformers import SentenceTransformer
            _model = SentenceTransformer(MODEL)
        return [float(v) for v in _model.encode(text, normalize_embeddings=True)]
    except Exception:
        return _hash_embed(text)

def cosine(a, b):
    return sum(x * y for x, y in zip(a, b))

def chunk_segments(segments, max_chars=800):
    """Group consecutive segments into embedding chunks with time span."""
    chunks, cur = [], None
    for s in segments:
        text = (s.get("corrected_text") or s.get("text") or "").strip()
        if not text:
            continue
        speaker = s.get("speaker") or "Unknown"
        if cur is None or cur["speaker"] != speaker or len(cur["text"]) + len(text) > max_chars:
            if cur:
                chunks.append(cur)
            cur = {"start": s.get("start"), "end": s.get("end"),
                   "speaker": speaker, "text": text}
        else:
            cur["text"] += " " + text
            cur["end"] = s.get("end")
    if cur:
        chunks.append(cur)
    return chunks

def store_embeddings(conn, date, segments):
    conn.execute("CREATE TABLE IF NOT EXISTS embeddings(id INTEGER PRIMARY KEY,"
                 "date TEXT,start_ts TEXT,end_ts TEXT,speaker TEXT,text TEXT,vector TEXT)")
    conn.execute("DELETE FROM embeddings WHERE date=?", (date,))
    n = 0
    for c in chunk_segments(segments):
        conn.execute("INSERT INTO embeddings(date,start_ts,end_ts,speaker,text,vector)"
                     " VALUES(?,?,?,?,?,?)",
                     (date, str(c["start"]), str(c["end"]), c["speaker"], c["text"],
                      json.dumps(embed(c["text"]))))
        n += 1
    conn.commit()
    return n

def search(conn, query, limit=10):
    try:
        rows = conn.execute("SELECT date,start_ts,speaker,text,vector FROM embeddings").fetchall()
    except Exception:
        return []
    q = embed(query)
    scored = []
    for r in rows:
        try:
            v = json.loads(r[4])
        except Exception:
            continue
        if len(v) == len(q):
            scored.append({"date": r[0], "start": r[1], "speaker": r[2],
                           "text": r[3], "score": round(cosine(q, v), 4)})
    return sorted(scored, key=lambda x: -x["score"])[:limit]

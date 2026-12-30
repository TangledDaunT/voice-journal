import os,sqlite3,json
from pathlib import Path
from .analytics import analyze_speakers
DB=Path(os.environ.get("VOICE_JOURNAL_DB",Path.home()/"voice-journal-data/voice_journal.db"))
def conn():
 DB.parent.mkdir(parents=True,exist_ok=True); c=sqlite3.connect(DB); c.row_factory=sqlite3.Row; return c
def init_db():
 c=conn(); c.executescript("""
 CREATE TABLE IF NOT EXISTS days(date TEXT PRIMARY KEY,summary TEXT,llm_output TEXT,cigarette_count INTEGER DEFAULT 0,sleep_start TEXT,sleep_end TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP);
 CREATE TABLE IF NOT EXISTS segments(id INTEGER PRIMARY KEY,date TEXT,start_ts TEXT,end_ts TEXT,speaker TEXT,text TEXT,corrected_text TEXT,source TEXT);
 CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,date TEXT,ts TEXT,type TEXT,detail TEXT);
 CREATE TABLE IF NOT EXISTS speakers(label TEXT PRIMARY KEY,name TEXT);
 CREATE TABLE IF NOT EXISTS recordings(id INTEGER PRIMARY KEY,date TEXT,path TEXT,kind TEXT,status TEXT);
 CREATE TABLE IF NOT EXISTS speaker_daily(date TEXT NOT NULL,speaker TEXT NOT NULL,
  speaking_time_seconds REAL NOT NULL,stress_level TEXT NOT NULL,emotion TEXT NOT NULL,
  speaking_style TEXT NOT NULL,segment_count INTEGER NOT NULL,PRIMARY KEY(date,speaker));
 CREATE TABLE IF NOT EXISTS media_audit(id INTEGER PRIMARY KEY,date TEXT NOT NULL,
  start_ts TEXT,end_ts TEXT,speaker TEXT,text TEXT NOT NULL,reason TEXT NOT NULL,
  confidence REAL NOT NULL);
 """); c.commit(); return c
def upsert_day(date,**kw):
 c=init_db(); c.execute("INSERT OR IGNORE INTO days(date) VALUES(?)",(date,))
 for k,v in kw.items(): c.execute(f"UPDATE days SET {k}=? WHERE date=?",(v,date))
 c.commit()
def add_segment(date,start,end,speaker,text,source="local",corrected=None):
 c=init_db(); c.execute("INSERT INTO segments(date,start_ts,end_ts,speaker,text,corrected_text,source) VALUES(?,?,?,?,?,?,?)",(date,str(start),str(end),speaker,text,corrected,source)); c.commit()
def add_event(date,ts,type_,detail):
 c=init_db(); c.execute("INSERT INTO events(date,ts,type,detail) VALUES(?,?,?,?)",(date,ts,type_,detail)); c.commit()
def set_speaker_name(label,name):
 c=init_db(); c.execute("INSERT INTO speakers(label,name) VALUES(?,?) ON CONFLICT(label) DO UPDATE SET name=excluded.name",(label,name)); c.commit()
def import_colab_result(path):
 with open(path) as f: d=json.load(f)
 date=d["date"]; c=init_db()
 with c:
  c.execute("INSERT INTO days(date,llm_output,summary,cigarette_count,sleep_start,sleep_end) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(date) DO UPDATE SET llm_output=excluded.llm_output,summary=excluded.summary,"
            "cigarette_count=excluded.cigarette_count,sleep_start=excluded.sleep_start,sleep_end=excluded.sleep_end",
            (date,d.get("llm_output"),d.get("summary"),d.get("cigarette_count",0),d.get("sleep_start"),d.get("sleep_end")))
  c.execute("DELETE FROM segments WHERE date=?",(date,))
  c.execute("DELETE FROM events WHERE date=?",(date,))
  c.execute("DELETE FROM speaker_daily WHERE date=?",(date,))
  c.execute("DELETE FROM media_audit WHERE date=?",(date,))
  c.executemany("INSERT INTO segments(date,start_ts,end_ts,speaker,text,corrected_text,source) VALUES(?,?,?,?,?,?,?)",
                [(date,str(s.get("recorded_start") or s.get("start")),str(s.get("recorded_end") or s.get("end")),s.get("speaker","Speaker 1"),s.get("text",""),s.get("corrected_text"),"colab") for s in d.get("segments",[])])
  c.executemany("INSERT INTO events(date,ts,type,detail) VALUES(?,?,?,?)",
                [(date,e.get("ts"),e.get("type"),e.get("detail","")) for e in d.get("events",[])])
  analyses = analyze_speakers(d.get("segments", []), date)
  c.executemany(
   "INSERT INTO speaker_daily(date,speaker,speaking_time_seconds,stress_level,emotion,speaking_style,segment_count) "
   "VALUES(?,?,?,?,?,?,?)",
   [(a["date"],a["speaker"],a["speaking_time_seconds"],a["stress_level"],a["emotion"],
     a["speaking_style"],a["segment_count"]) for a in analyses])
  c.executemany(
   "INSERT INTO media_audit(date,start_ts,end_ts,speaker,text,reason,confidence) VALUES(?,?,?,?,?,?,?)",
   [(date,str(m.get("start")),str(m.get("end")),m.get("speaker"),m.get("text",""),
     m.get("reason","unspecified"),m.get("confidence",0.0)) for m in d.get("media_audit",[])])
 # embed transcript chunks into local vector store for semantic search
 try:
  from .embeddings import store_embeddings
  store_embeddings(c,date,d.get("segments",[]))
 except Exception as ex:
  print("embedding skipped:",ex)
 return date
def seed_today():
 c=init_db()
 if not c.execute("SELECT 1 FROM events WHERE date='2026-12-30' AND type='cigarette'").fetchone():
  upsert_day("2026-12-30",cigarette_count=1,summary="Recording running 13:00-03:00. Colab transcription pending.")
  add_event("2026-12-30","14:56","cigarette","Smoked 14:56 IST, MQ2 rise from 15:00, peak delta 107 at 15:05, detected with threshold 70")

import os,sqlite3,json
from collections import defaultdict
from pathlib import Path
from .analytics import analyze_speakers
from .config import DATA
from .colab_pipeline import merge_speakers, map_recording_times
from .media import remove_media_segments
from .time_utils import format_ist
DB=Path(os.environ.get("VOICE_JOURNAL_DB",Path.home()/"voice-journal-data/voice_journal.db"))
_MEDIA_CLASSIFIER_VERSION = 4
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
  confidence REAL NOT NULL,stage TEXT NOT NULL DEFAULT 'post_asr');
 """); c.commit(); _migrate(c); return c

def _ensure_columns(connection, table, columns):
 existing = {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}
 for name, declaration in columns.items():
  if name not in existing:
   connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")

def _migrate(c):
 _ensure_columns(c, "days", {
  "summary_json": "TEXT",
  "media_classifier_version": "INTEGER NOT NULL DEFAULT 0",
  "transcription_model": "TEXT",
  "summary_model": "TEXT",
  "transcript_source": "TEXT",
  "colab_status": "TEXT",
  "colab_error": "TEXT",
  "retry_count": "INTEGER NOT NULL DEFAULT 0",
 })
 _ensure_columns(c, "segments", {
  "source_type": "TEXT NOT NULL DEFAULT 'speech'",
  "confidence": "REAL",
  "emotion": "TEXT",
  "stress_score": "INTEGER",
  "audio_start": "REAL",
  "audio_end": "REAL",
 })
 _ensure_columns(c, "speaker_daily", {
  "stress_score": "INTEGER NOT NULL DEFAULT 0",
  "stress_count": "INTEGER NOT NULL DEFAULT 0",
  "emotion_distribution": "TEXT NOT NULL DEFAULT '{}'",
  "words_per_minute": "REAL NOT NULL DEFAULT 0",
  "analysis_basis": "TEXT NOT NULL DEFAULT 'transcript heuristic estimate'",
 })
 _ensure_columns(c, "media_audit", {
  "stage": "TEXT NOT NULL DEFAULT 'post_asr'",
 })
 c.execute("CREATE INDEX IF NOT EXISTS idx_segments_date_time ON segments(date,start_ts)")
 c.execute("CREATE INDEX IF NOT EXISTS idx_events_date_time ON events(date,ts)")
 c.commit()
 _reclassify_stale_days(c)

def _event_count(events, fallback=0):
 sensor_cigarettes = events.get("esp32", {}).get("cigarettes")
 if isinstance(sensor_cigarettes, list):
  return len(sensor_cigarettes)
 cigarette_events = [event for event in events.get("events", [])
                     if str(event.get("type", "")).lower() == "cigarette"]
 return len(cigarette_events) if cigarette_events else max(0, int(fallback or 0))

def _sensor_events(data):
 sensor=data.get("esp32") or {}
 result=[]
 for event_type,key in (("cigarette","cigarettes"),
                        ("cigarette_near_miss","cigarette_near_misses"),
                        ("likely_sleep","sleep")):
  for event in sensor.get(key,[]) or []:
   timestamp=event.get("start_iso") or event.get("end_iso")
   if timestamp:
    result.append({
     "ts":timestamp,"type":event_type,
     "detail":json.dumps(event,ensure_ascii=False),
    })
 return result

def _grounded_summary(segments, events, cigarette_count, media_count=0):
 citations = []
 for index, segment in enumerate(segments, 1):
  text = (segment.get("text") or segment.get("corrected_text") or "").strip()
  if not text:
   continue
  citations.append({
   "id": f"S{index:04d}",
   "start": segment.get("recorded_start") or segment.get("start"),
   "end": segment.get("recorded_end") or segment.get("end"),
   "speaker": segment.get("speaker") or "Unknown",
   "text": text[:240],
  })
 event_citations = []
 for index, event in enumerate(events, 1):
  if str(event.get("type", "")).lower() not in ("cigarette", "likely_sleep", "sleep"):
   continue
  event_citations.append({
   "id": f"E{index:03d}", "type": event.get("type"),
   "time": event.get("ts"), "detail": event.get("detail", ""),
  })
 if citations:
  excerpt = citations[0]
  sentence = f'Conversation included: "{excerpt["text"]}"'
  if excerpt["start"] is not None:
   sentence += f" [{excerpt['id']}, {format_ist(excerpt['start'])}]"
 else:
  sentence = ("Mostly background media was excluded; no reliable conversation "
              "transcript was available." if media_count else
              "No reliable conversation transcript was available.")
 if cigarette_count:
  times = [format_ist(event.get("time")) for event in event_citations
           if str(event.get("type", "")).lower() == "cigarette" and event.get("time")]
  sentence += f" Room-sensor events recorded {cigarette_count} cigarette"
  sentence += "s" if cigarette_count != 1 else ""
  if times:
   sentence += " at " + ", ".join(times) + "."
  else:
   sentence += "."
 else:
  sentence += " No cigarette event was recorded by the room sensor."
 return {
  "text": sentence,
  "citations": citations[:1],
  "events": event_citations,
  "source": "non-media transcript and recorded events",
 }

def _refresh_day_summary(c, date, force=False):
 day=c.execute("SELECT cigarette_count,summary_json FROM days WHERE date=?",(date,)).fetchone()
 if not day:
  return None
 if not force and day["summary_json"]:
  try:
   current=json.loads(day["summary_json"])
   if current.get("source")=="non-media transcript and recorded events":
    return current
  except (TypeError,json.JSONDecodeError):
   pass
 segments=[dict(row) for row in c.execute(
  "SELECT start_ts AS recorded_start,end_ts AS recorded_end,speaker,text,corrected_text "
  "FROM segments WHERE date=? AND COALESCE(source_type,'speech')!='media' ORDER BY start_ts",
  (date,))]
 events=[dict(row) for row in c.execute(
  "SELECT ts,type,detail FROM events WHERE date=? ORDER BY ts",(date,))]
 sensor_count=sum(str(event.get("type","")).lower()=="cigarette" for event in events)
 cigarette_count=sensor_count if sensor_count else day["cigarette_count"]
 media_count=c.execute("SELECT COUNT(*) FROM media_audit WHERE date=?",(date,)).fetchone()[0]
 summary=_grounded_summary(segments,events,cigarette_count,media_count)
 encoded=json.dumps(summary,ensure_ascii=False)
 c.execute("UPDATE days SET summary=?,llm_output=?,summary_json=?,cigarette_count=? WHERE date=? "
  "AND (summary IS NOT ? OR llm_output IS NOT ? OR summary_json IS NOT ? OR cigarette_count IS NOT ?)",
  (summary["text"],summary["text"],encoded,cigarette_count,date,
   summary["text"],summary["text"],encoded,cigarette_count))
 c.commit()
 return summary

def refresh_day_summary(date, force=False):
 return _refresh_day_summary(init_db(), date, force)

def _rebuild_speaker_daily(c, date):
 rows = [dict(row) for row in c.execute(
  "SELECT start_ts AS recorded_start,end_ts AS recorded_end,speaker,text,corrected_text "
  "FROM segments WHERE date=? ORDER BY start_ts,id", (date,))]
 analyses = analyze_speakers(rows, date)
 c.execute("DELETE FROM speaker_daily WHERE date=?", (date,))
 c.executemany(
  "INSERT INTO speaker_daily(date,speaker,speaking_time_seconds,stress_level,emotion,"
  "speaking_style,segment_count,stress_score,stress_count,emotion_distribution,"
  "words_per_minute,analysis_basis) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
  [(item["date"],item["speaker"],item["speaking_time_seconds"],item["stress_level"],
    item["emotion"],item["speaking_style"],item["segment_count"],item["stress_score"],
    item["stress_count"],json.dumps(item["emotion_distribution"]),
    item["words_per_minute"],item["analysis_basis"]) for item in analyses])

def _reclassify_stale_days(c):
 stale_dates = [row["date"] for row in c.execute(
  "SELECT date FROM days WHERE COALESCE(media_classifier_version,0)<?",
  (_MEDIA_CLASSIFIER_VERSION,))]
 for date in stale_dates:
  stored = [dict(row) for row in c.execute(
   "SELECT id,start_ts,end_ts,speaker,text,corrected_text FROM segments "
   "WHERE date=? ORDER BY start_ts,id", (date,))]
  classifier_input = [{
   "id": row["id"], "start": row["start_ts"], "end": row["end_ts"],
   "speaker": row["speaker"], "text": row["text"],
   "corrected_text": row["corrected_text"],
  } for row in stored]
  kept, detected = remove_media_segments(classifier_input)
  kept_ids = {item["id"] for item in kept}
  removed_ids = [row["id"] for row in stored if row["id"] not in kept_ids]
  for item in detected:
   exists = c.execute(
    "SELECT 1 FROM media_audit WHERE date=? AND start_ts IS ? AND end_ts IS ? AND text=?",
    (date, str(item.get("start")), str(item.get("end")), item.get("text", ""))).fetchone()
   if not exists:
    c.execute(
     "INSERT INTO media_audit(date,start_ts,end_ts,speaker,text,reason,confidence,stage) "
     "VALUES(?,?,?,?,?,?,?,?)",
     (date, str(item.get("start")), str(item.get("end")), item.get("speaker"),
      item.get("text", ""), item.get("reason", "unspecified"),
      float(item.get("confidence") or 0.0), item.get("stage", "post_asr")))
  if removed_ids:
   c.executemany("DELETE FROM segments WHERE id=?", [(segment_id,) for segment_id in removed_ids])
  seen = set()
  for row in c.execute(
   "SELECT id,start_ts,end_ts,speaker,text FROM media_audit WHERE date=? ORDER BY id",
   (date,)).fetchall():
   key = (row["start_ts"], row["end_ts"], row["text"])
   if key in seen:
    c.execute("DELETE FROM media_audit WHERE id=?", (row["id"],))
   else:
    seen.add(key)
  _rebuild_speaker_daily(c, date)
  _refresh_day_summary(c, date, force=True)
  c.execute("UPDATE days SET media_classifier_version=? WHERE date=?",
            (_MEDIA_CLASSIFIER_VERSION, date))
  c.commit()

def upsert_day(date,**kw):
 c=init_db(); c.execute("INSERT OR IGNORE INTO days(date) VALUES(?)",(date,))
 for k,v in kw.items(): c.execute(f"UPDATE days SET {k}=? WHERE date=?",(v,date))
 c.commit()
def add_segment(date,start,end,speaker,text,source="local",corrected=None):
 c=init_db(); c.execute("INSERT INTO segments(date,start_ts,end_ts,speaker,text,corrected_text,source) VALUES(?,?,?,?,?,?,?)",(date,str(start),str(end),speaker,text,corrected,source)); c.commit(); refresh_day_summary(date,force=True)
def add_event(date,ts,type_,detail):
 c=init_db(); c.execute("INSERT INTO events(date,ts,type,detail) VALUES(?,?,?,?)",(date,ts,type_,detail)); c.commit(); refresh_day_summary(date,force=True)
def set_speaker_name(label,name):
 c=init_db(); c.execute("INSERT INTO speakers(label,name) VALUES(?,?) ON CONFLICT(label) DO UPDATE SET name=excluded.name",(label,name)); c.commit()
def _read_optional_json(path):
 path = Path(path) if path is not None else None
 if path is None:
  return None
 if not path.exists():
  raise FileNotFoundError(f"Colab import input not found: {path}")
 with path.open(encoding="utf-8") as f:
  return json.load(f)

def _companion_path(result_path, supplied_path, name):
 if supplied_path is not None:
  return Path(supplied_path)
 candidate = result_path.parent / name
 return candidate if candidate.is_file() else None

def _cap_speakers(segments, limit=4):
 for segment in segments:
  label = str(segment.get("speaker") or "").strip().lower()
  if label in ("", "unknown", "speaker ?", "unidentified", "none"):
   segment["speaker"] = "Unknown"
 durations = defaultdict(float)
 for segment in segments:
  speaker = segment.get("speaker") or "Unknown"
  if speaker == "Unknown":
   continue
  try:
   duration = float(segment["end"]) - float(segment["start"])
  except (KeyError, TypeError, ValueError):
   duration = 0.0
  durations[speaker] += max(0.0, duration)
 keep = {
  speaker for speaker, _ in sorted(
   durations.items(), key=lambda item: (-item[1], item[0])
  )[:limit]
 }
 for segment in segments:
  if segment.get("speaker") not in keep and segment.get("speaker") != "Unknown":
   segment["speaker"] = "Unknown"

def _prepare_import_data(data, diarization, manifest):
 segments = [dict(segment) for segment in data.get("segments", [])]
 existing_audit = [dict(item) for item in data.get("media_audit", [])]
 turns = diarization.get("turns", []) if isinstance(diarization, dict) else []
 if turns:
  merge_speakers(segments, turns)
  merge_speakers(existing_audit, turns)
 for segment in segments:
  if segment.get("speaker") in (None, "", "Speaker ?"):
   segment["speaker"] = "Unknown"
 for item in existing_audit:
  if item.get("speaker") in (None, "", "Speaker ?"):
   item["speaker"] = "Unknown"
 if manifest:
  map_recording_times(segments, manifest.get("timestamp_map", []))
  map_recording_times(existing_audit, manifest.get("timestamp_map", []))

 segments, detected_audit = remove_media_segments(segments)
 if manifest and manifest.get("date"):
  from .enrollment import load_enrollment
  from .speaker_prior import identify_after_media
  from .speakers import load_cluster_profiles
  cluster_profiles = load_cluster_profiles(
   manifest["date"], root=DATA / "speaker-clusters"
  )
  if cluster_profiles and any(segment.get("cluster_id") for segment in segments):
   identify_after_media(
    segments, cluster_profiles,
    list(load_enrollment()["people"].values()), manifest["date"],
   )
 _cap_speakers(segments)
 media_audit = []
 seen = set()
 for item in [*existing_audit, *detected_audit]:
  key = (item.get("start"), item.get("end"), item.get("text", ""),
         item.get("reason", "unspecified"))
  if key not in seen:
   seen.add(key)
   media_audit.append(item)
 return segments, media_audit

def import_colab_result(path, diarization_path=None, manifest_path=None):
 path = Path(path)
 with path.open(encoding="utf-8") as f: d=json.load(f)
 diarization_path = _companion_path(path, diarization_path, "diarization.json")
 manifest_path = _companion_path(path, manifest_path, "manifest.json")
 diarization = _read_optional_json(diarization_path)
 manifest = _read_optional_json(manifest_path)
 segments, media_audit = _prepare_import_data(d, diarization, manifest)
 date=d["date"]; c=init_db()
 cigarette_count=_event_count(d,d.get("cigarette_count",0))
 events=(_sensor_events(d) if "cigarettes" in (d.get("esp32") or {})
         else d.get("events",[]))
 models=d.get("model") if isinstance(d.get("model"),dict) else {}
 transcription_model=models.get("transcription")
 transcript_source="local_fallback" if "local" in str(transcription_model or "").lower() else "colab"
 summary_model=models.get("summarization")
 sleep_periods=[event for event in events if event.get("type")=="likely_sleep"]
 sleep_start=sleep_periods[0]["ts"] if sleep_periods else d.get("sleep_start")
 sleep_end=sleep_periods[-1]["ts"] if sleep_periods else d.get("sleep_end")
 with c:
  c.execute("INSERT INTO days(date,llm_output,summary,cigarette_count,sleep_start,sleep_end,media_classifier_version,transcription_model,summary_model,transcript_source) VALUES(?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(date) DO UPDATE SET llm_output=excluded.llm_output,summary=excluded.summary,"
            "cigarette_count=excluded.cigarette_count,sleep_start=excluded.sleep_start,sleep_end=excluded.sleep_end,"
            "media_classifier_version=excluded.media_classifier_version,"
            "transcription_model=excluded.transcription_model,summary_model=excluded.summary_model,transcript_source=excluded.transcript_source",
            (date,d.get("llm_output"),"",cigarette_count,sleep_start,sleep_end,
             _MEDIA_CLASSIFIER_VERSION,transcription_model,summary_model,transcript_source))
  c.execute("DELETE FROM segments WHERE date=?",(date,))
  c.execute("DELETE FROM events WHERE date=?",(date,))
  c.execute("DELETE FROM speaker_daily WHERE date=?",(date,))
  c.execute("DELETE FROM media_audit WHERE date=?",(date,))
  c.executemany("INSERT INTO segments(date,start_ts,end_ts,speaker,text,corrected_text,source,source_type,confidence,emotion,stress_score,audio_start,audio_end) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [(date,str(s.get("recorded_start") or s.get("start")),str(s.get("recorded_end") or s.get("end")),s.get("speaker","Unknown"),s.get("text",""),s.get("corrected_text"),"colab","speech",s.get("confidence"),s.get("emotion"),s.get("stress_score"),s.get("start"),s.get("end")) for s in segments])
  c.executemany("INSERT INTO events(date,ts,type,detail) VALUES(?,?,?,?)",
                [(date,e.get("ts"),e.get("type"),e.get("detail","")) for e in events])
  analyses = analyze_speakers(segments, date)
  c.executemany(
   "INSERT INTO speaker_daily(date,speaker,speaking_time_seconds,stress_level,emotion,speaking_style,segment_count,stress_score,stress_count,emotion_distribution,words_per_minute,analysis_basis) "
   "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
   [(a["date"],a["speaker"],a["speaking_time_seconds"],a["stress_level"],a["emotion"],
     a["speaking_style"],a["segment_count"],a["stress_score"],a["stress_count"],
     json.dumps(a["emotion_distribution"]),a["words_per_minute"],a["analysis_basis"])
    for a in analyses])
  c.executemany(
   "INSERT INTO media_audit(date,start_ts,end_ts,speaker,text,reason,confidence,stage) VALUES(?,?,?,?,?,?,?,?)",
   [(date,str(m.get("recorded_start") or m.get("start")),
     str(m.get("recorded_end") or m.get("end")),m.get("speaker"),m.get("text",""),
     m.get("reason","unspecified"),m.get("confidence",0.0),
     m.get("stage","post_asr")) for m in media_audit])
 summary=_grounded_summary(segments,events,cigarette_count,len(media_audit))
 c.execute("UPDATE days SET summary=?,llm_output=?,summary_json=? WHERE date=?",
  (summary["text"],summary["text"],json.dumps(summary,ensure_ascii=False),date))
 c.commit()
 # embed only kept speech segments into the local vector store
 from .embeddings import store_embeddings
 store_embeddings(c,date,segments)
 return date
def seed_today():
 from datetime import datetime
 from .time_utils import IST
 today=datetime.now(IST).date().isoformat()
 c=init_db()
 legacy=c.execute(
  "DELETE FROM events WHERE date=? AND type='cigarette' AND detail=?",
  (today,"Smoked 14:56 IST, MQ2 rise from 15:00, peak delta 107 at 15:05, detected with threshold 70"),
 ).rowcount
 c.commit()
 if legacy:
  c.execute("UPDATE days SET cigarette_count=0 WHERE date=? AND cigarette_count=1",(today,))
  c.commit()
 if c.execute("SELECT 1 FROM days WHERE date=?",(today,)).fetchone():
  refresh_day_summary(today,force=bool(legacy))

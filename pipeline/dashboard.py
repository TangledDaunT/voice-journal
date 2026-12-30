import json,html
from datetime import date
from http.server import BaseHTTPRequestHandler,HTTPServer
from urllib.parse import parse_qs,urlparse
from pathlib import Path
from .db import init_db,seed_today,set_speaker_name
from .analytics import weekly_report
from .embeddings import search as vector_search
def data():
 seed_today(); c=init_db()
 rec=sorted(str(p) for p in (Path.home()/"voice-journal-data/recordings").glob("*"))[-10:]
 return {"days":[dict(r) for r in c.execute("SELECT * FROM days ORDER BY date DESC")],
 "segments":[dict(r) for r in c.execute("SELECT * FROM segments ORDER BY date DESC,start_ts LIMIT 500")],
 "events":[dict(r) for r in c.execute("SELECT * FROM events ORDER BY date DESC,ts")],
 "speakers":[dict(r) for r in c.execute("SELECT * FROM speakers")],
 "speaker_daily":[dict(r) for r in c.execute("SELECT * FROM speaker_daily ORDER BY date DESC,speaker")],
 "media_audit":[dict(r) for r in c.execute("SELECT * FROM media_audit ORDER BY date DESC,start_ts")],
 "recordings":rec}
class H(BaseHTTPRequestHandler):
 def do_GET(self):
  u=urlparse(self.path)
  if u.path=="/api/weekly":
   c=init_db()
   end=parse_qs(u.query).get("end",[""])[0] or date.today().isoformat()
   b=json.dumps(weekly_report(c,end),ensure_ascii=False).encode()
   self.send_response(200); self.send_header("Content-Type","application/json"); self.end_headers(); self.wfile.write(b); return
  if u.path=="/api/search":
   q=parse_qs(u.query).get("q",[""])[0]
   b=json.dumps(vector_search(init_db(),q),ensure_ascii=False).encode(); self.send_response(200); self.send_header("Content-Type","application/json"); self.end_headers(); self.wfile.write(b); return
  if u.path=="/api/status":
   b=json.dumps(data(),ensure_ascii=False).encode(); self.send_response(200); self.send_header("Content-Type","application/json"); self.end_headers(); self.wfile.write(b); return
  d=data(); day=d["days"][0] if d["days"] else {}
  end_date=day.get("date") or date.today().isoformat()
  week=weekly_report(init_db(),end_date)
  ev="".join(f"<li>{html.escape(str(e['date']))} {html.escape(str(e['ts']))} <b>{html.escape(str(e['type']))}</b> {html.escape(str(e['detail']))}</li>" for e in d["events"])
  seg="".join(f"<p><b>{html.escape(str(s['speaker']))}</b> [{html.escape(str(s['start_ts']))}] {html.escape(str(s['corrected_text'] or s['text']))}</p>" for s in d["segments"]) or "<p>Transcript pending Colab run.</p>"
  spk="".join(f"<li>{html.escape(s['label'])}: {html.escape(s['name'] or 'unnamed')}</li>" for s in d["speakers"]) or "<li>Speaker 1/2/3 appear after diarization; rename below.</li>"
  daily="".join(f"<li>{html.escape(str(s['speaker']))}: {s['speaking_time_seconds']:.0f}s; stress estimate {html.escape(s['stress_level'])}; emotion {html.escape(s['emotion'])}; style {html.escape(s['speaking_style'])}</li>" for s in d["speaker_daily"] if s["date"]==end_date) or "<li>No speaker metrics yet.</li>"
  weekly="".join(f"<li>{html.escape(s['speaker'])} ({s['regular_or_guest']}): {s['speaking_time_seconds']:.0f}s; stress {html.escape(s['stress_level'])}; emotion {html.escape(s['emotion'])}; style {html.escape(s['speaking_style'])}; active {s['active_days']} days</li>" for s in week["speakers"]) or "<li>No weekly speaker metrics yet.</li>"
  audit="".join(f"<li>{html.escape(str(m['date']))} [{html.escape(str(m['start_ts']))}] {html.escape(str(m['speaker'] or 'Unknown'))}: {html.escape(m['text'])} - {html.escape(m['reason'])} ({m['confidence']:.0%})</li>" for m in d["media_audit"]) or "<li>No media speech filtered.</li>"
  rec="".join(f"<li>{html.escape(r)}</li>" for r in d["recordings"]) or "<li>No recordings yet</li>"
  page=f"""<!doctype html><meta charset=utf-8><title>Voice Journal</title><style>body{{font-family:system-ui;max-width:900px;margin:24px auto;padding:0 16px;background:#111;color:#eee}}section{{background:#1c1c1c;padding:16px;border-radius:12px;margin:14px 0}}input,button{{padding:8px}}</style>
<h1>Voice Journal Dashboard</h1><p>Recording window 1 PM to 3 AM IST, condenser mic, local cleaning and diarization, Colab big Whisper + 7B.</p>
<section><h2>Today {html.escape(str(day.get('date','')))}</h2><p>Cigarettes: <b>{day.get('cigarette_count',0)}</b></p><p>Sleep: {html.escape(str(day.get('sleep_start') or 'not detected yet'))} to {html.escape(str(day.get('sleep_end') or ''))}</p><p>{html.escape(str(day.get('summary') or ''))}</p><pre>{html.escape(str(day.get('llm_output') or 'LLM output pending Colab.'))}</pre></section>
<section><h2>Events (ESP32)</h2><ul>{ev}</ul></section>
<section><h2>Speakers</h2><ul>{spk}</ul><form method=POST action=/speaker><input name=label placeholder='Speaker 1'><input name=name placeholder='Shreyansh'><button>Rename speaker</button></form></section>
<section><h2>Daily speaker analysis</h2><p>Stress and emotion are transcript-based heuristics, not clinical measurements.</p><ul>{daily}</ul></section>
<section><h2>Weekly speaker report ({html.escape(week['start_date'])} to {html.escape(week['end_date'])})</h2><ul>{weekly}</ul></section>
<section><h2>Filtered media audit</h2><ul>{audit}</ul></section>
<section><h2>Transcript</h2>{seg}</section>
<section><h2>Semantic search</h2><form method=GET action=/api/search><input name=q placeholder='fuse box, cigarette, kaam'><button>Search journal</button></form></section><section><h2>Recordings</h2><ul>{rec}</ul></section>
<section><h2>Past days</h2><ul>{''.join('<li>'+html.escape(str(x['date']))+' cigarettes '+str(x['cigarette_count'])+'</li>' for x in d['days'])}</ul></section>"""
  b=page.encode(); self.send_response(200); self.send_header("Content-Type","text/html; charset=utf-8"); self.end_headers(); self.wfile.write(b)
 def do_POST(self):
  n=int(self.headers.get("Content-Length",0)); q=parse_qs(self.rfile.read(n).decode())
  if self.path=="/speaker": set_speaker_name(q["label"][0],q["name"][0])
  self.send_response(303); self.send_header("Location","/"); self.end_headers()
if __name__=="__main__": HTTPServer(("0.0.0.0",8896),H).serve_forever()

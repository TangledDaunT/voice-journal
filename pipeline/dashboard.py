import hashlib
import json
import mimetypes
import re
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .analytics import analysis_speaker_labels, weekly_report
from .config import DATA, RECORDINGS
from .db import init_db, refresh_day_summary, seed_today, set_speaker_name
from .embeddings import search as vector_search
from .time_utils import IST, format_ist, parse_journal_time

SUPPORTED_AUDIO = {".mp3", ".wav", ".m4a", ".ogg"}
UNKNOWN_SPEAKERS = {"", "unknown", "speaker ?", "unidentified", "none"}
_AUDIO_PATHS = {}


def display_speaker(label, names=None, source_type="speech"):
    if source_type == "media":
        return "Background media excluded"
    label = str(label or "").strip()
    if label.lower() in UNKNOWN_SPEAKERS:
        return "Unidentified speaker"
    names = names or {}
    if names.get(label):
        return names[label]
    match = re.fullmatch(r"Speaker\s+(\d+)", label, re.I)
    if match:
        number = int(match.group(1))
        return "Guest" if number > 2 else "Main speaker"
    return label


def _speaker_aliases(report, names=None):
    names = names or {}
    aliases = {}
    rank = analysis_speaker_labels(report.get("speakers", []))
    records = {speaker["speaker"]: speaker for speaker in report.get("speakers", [])}
    main_number = 0
    guest_number = 0
    for label, alias in rank.items():
        if names.get(label):
            continue
        if records[label]["regular_or_guest"] == "regular" and alias in {
            "Speaker 1", "Speaker 2",
        }:
            main_number += 1
            aliases[label] = f"Main speaker {main_number}"
        else:
            guest_number += 1
            aliases[label] = f"Guest {guest_number}"
    return aliases


def _recording_start(path):
    sidecar = path.with_suffix(".json")
    if sidecar.is_file():
        try:
            metadata = json.loads(sidecar.read_text(encoding="utf-8"))
            start = parse_journal_time(metadata.get("start"))
            if start:
                return start
        except (OSError, ValueError, TypeError):
            pass
    manifest_path = path.parent / "manifest.json"
    if path.name == "cleaned.mp3" and manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            first = (manifest.get("timestamp_map") or [])[0]
            start = parse_journal_time(first.get("source_start"))
            if start:
                return start + timedelta(seconds=float(first.get("orig_start", 0)))
        except (OSError, ValueError, TypeError, IndexError, KeyError):
            pass
    for pattern in ("%Y-%m-%d %H%M%S", "%Y%m%d_%H%M%S", "%Y-%m-%d_%H-%M-%S"):
        try:
            return datetime.strptime(f"{path.parent.name} {path.stem}", pattern).replace(tzinfo=IST)
        except ValueError:
            continue
    return None


def recording_items():
    global _AUDIO_PATHS
    roots = [Path(RECORDINGS), Path(DATA / "colab-bundles")]
    items = []
    seen = set()
    paths = {}
    for root in roots:
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in SUPPORTED_AUDIO:
                continue
            resolved = path.resolve()
            try:
                resolved.relative_to(root.resolve())
            except ValueError:
                continue
            start = _recording_start(path)
            if not start:
                continue
            token = hashlib.sha256(str(resolved).encode()).hexdigest()[:20]
            if token in seen:
                continue
            seen.add(token)
            paths[token] = resolved
            items.append({
                "id": token,
                "date": start.date().isoformat(),
                "start": start.isoformat(),
                "name": path.name,
                "kind": "cleaned" if path.name == "cleaned.mp3" else "raw",
                "url": f"/audio/{token}",
                "size": resolved.stat().st_size,
            })
    connection = init_db()
    for row in connection.execute("SELECT date,path,kind FROM recordings WHERE path IS NOT NULL"):
        path = Path(row["path"])
        if not path.is_file() or path.suffix.lower() not in SUPPORTED_AUDIO:
            continue
        resolved = path.resolve()
        try:
            if not any(resolved.is_relative_to(root.resolve()) for root in roots if root.exists()):
                continue
        except (OSError, ValueError):
            continue
        token = hashlib.sha256(str(resolved).encode()).hexdigest()[:20]
        if token in seen:
            continue
        seen.add(token)
        paths[token] = resolved
        start = _recording_start(path) or parse_journal_time(row["date"] + "T13:00:00")
        if start:
            items.append({
                "id": token, "date": row["date"], "start": start.isoformat(),
                "name": path.name, "kind": row["kind"] or "raw",
                "url": f"/audio/{token}",
                "size": resolved.stat().st_size,
            })
    _AUDIO_PATHS = paths
    return sorted(items, key=lambda item: (item["start"], item["name"]), reverse=True)


def _find_recording(token):
    return next((item for item in recording_items() if item["id"] == token), None)


def data(selected_date=None):
    seed_today()
    connection = init_db()
    if selected_date:
        refresh_day_summary(selected_date)
    days = [dict(row) for row in connection.execute(
        "SELECT date,cigarette_count,sleep_start,sleep_end FROM days ORDER BY date DESC"
    )]
    selected_date = selected_date or (days[0]["date"] if days else datetime.now(IST).date().isoformat())
    day = connection.execute("SELECT * FROM days WHERE date=?", (selected_date,)).fetchone()
    if day:
        refresh_day_summary(selected_date)
        day = connection.execute("SELECT * FROM days WHERE date=?", (selected_date,)).fetchone()
    segments = [dict(row) for row in connection.execute(
        "SELECT * FROM segments WHERE date=? ORDER BY start_ts,id LIMIT 5000", (selected_date,)
    )]
    events = [dict(row) for row in connection.execute(
        "SELECT * FROM events WHERE date=? ORDER BY ts,id", (selected_date,)
    )]
    media = [dict(row) for row in connection.execute(
        "SELECT * FROM media_audit WHERE date=? ORDER BY start_ts,id", (selected_date,)
    )]
    media_stage_counts = {}
    for item in media:
        stage = item.get("stage") or "post_asr"
        media_stage_counts[stage] = media_stage_counts.get(stage, 0) + 1
    speakers = [dict(row) for row in connection.execute("SELECT * FROM speakers")]
    names = {row["label"]: row["name"] for row in speakers if row["name"]}
    daily = [dict(row) for row in connection.execute(
        "SELECT * FROM speaker_daily WHERE date=? ORDER BY speaker", (selected_date,)
    )]
    total_speaking_seconds = sum(float(item.get("speaking_time_seconds") or 0) for item in daily)
    speaker_stats = [{
        "speaker": item["speaker"],
        "speaking_seconds": float(item.get("speaking_time_seconds") or 0),
        "segment_count": int(item.get("segment_count") or 0),
        "share": (
            float(item.get("speaking_time_seconds") or 0) / total_speaking_seconds
            if total_speaking_seconds else 0.0
        ),
    } for item in daily]
    try:
        from .enrollment import enrollment_status
        enrollments = enrollment_status()
    except (OSError, ValueError, TypeError):
        enrollments = [{
            "name": name, "enrolled": False, "seconds": 0.0,
            "target_seconds": 90, "complete": False,
        } for name in ("Shreyansh", "Shivangi")]
    metrics = {"status": "not_run"}
    for metrics_path in (Path(__file__).resolve().parents[1] / "eval/golden/metrics.json",
                         Path(DATA) / "golden_metrics.json"):
        if metrics_path.is_file():
            try:
                loaded_metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
                if isinstance(loaded_metrics, dict):
                    metrics = loaded_metrics
                    metrics.setdefault("status", "available")
                else:
                    metrics = {"status": "not_run"}
            except (OSError, json.JSONDecodeError):
                metrics = {"status": "not_run"}
            break
    aliases = _speaker_aliases(weekly_report(connection, selected_date), names)
    display_names = {**aliases, **names}
    summary = json.loads(day["summary_json"]) if day and day["summary_json"] else None
    confidences = [
        float(segment["confidence"]) for segment in segments
        if segment.get("confidence") is not None
    ]
    day_data = dict(day) if day else {}
    day_data["asr_confidence"] = (
        sum(confidences) / len(confidences) if confidences else None
    )
    day_data["asr_confidence_count"] = len(confidences)
    for segment in segments:
        segment["speaker_id"] = segment.get("speaker")
        segment["speaker"] = display_speaker(segment.get("speaker"), display_names)
    for segment in media:
        segment["speaker_id"] = segment.get("speaker")
        segment["speaker"] = display_speaker(segment.get("speaker"), display_names, "media")
    for speaker in daily:
        speaker["speaker_id"] = speaker.get("speaker")
        speaker["speaker"] = display_speaker(speaker.get("speaker"), display_names)
    if summary:
        for citation in summary.get("citations", []):
            citation["speaker"] = display_speaker(citation.get("speaker"), display_names)
    return {
        "date": selected_date,
        "day": day_data,
        "summary": summary,
        "days": days,
        "segments": segments,
        "events": events,
        "media": media,
        "media_excluded_count": len(media),
        "media_excluded_by_stage": media_stage_counts,
        "enrollment": enrollments,
        "speaker_stats": speaker_stats,
        "metrics": metrics,
        "speaker_names": names,
        "speaker_aliases": aliases,
        "speaker_daily": daily,
        "recordings": [item for item in recording_items() if item["date"] == selected_date],
    }


class H(BaseHTTPRequestHandler):
    server_version = "VoiceJournal/2"

    def _json(self, value, status=200):
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        request = urlparse(self.path)
        query = parse_qs(request.query)
        if request.path == "/api/status":
            selected = query.get("date", [None])[0]
            self._json(data(selected))
            return
        if request.path == "/api/recordings":
            self._json(recording_items())
            return
        if request.path == "/api/weekly":
            end = query.get("end", [None])[0] or datetime.now(IST).date().isoformat()
            connection = init_db()
            report = weekly_report(connection, end)
            names = {row["label"]: row["name"] for row in connection.execute(
                "SELECT label,name FROM speakers WHERE name IS NOT NULL"
            )}
            aliases = _speaker_aliases(report, names)
            display_names = {**aliases, **names}
            for speaker in report["speakers"]:
                speaker["speaker_id"] = speaker.get("speaker")
                speaker["speaker"] = display_speaker(speaker.get("speaker"), display_names)
            self._json(report)
            return
        if request.path == "/api/search":
            self._json(vector_search(init_db(), query.get("q", [""])[0]))
            return
        if request.path.startswith("/audio/"):
            self._audio(request.path.rsplit("/", 1)[-1])
            return
        if request.path != "/":
            self.send_error(404)
            return
        body = self._page().encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _audio(self, token):
        item = _find_recording(token)
        if not item:
            self.send_error(404)
            return
        path = _AUDIO_PATHS.get(token)
        if path is None or not path.is_file():
            self.send_error(404)
            return
        size = path.stat().st_size
        start, end, status = 0, size - 1, 200
        range_header = self.headers.get("Range")
        if range_header:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
            if not match or (not match.group(1) and not match.group(2)):
                self.send_error(416)
                return
            if match.group(1):
                start = int(match.group(1))
                end = int(match.group(2)) if match.group(2) else size - 1
            else:
                suffix_length = int(match.group(2))
                start = max(0, size - suffix_length)
            if start >= size or end < start:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            end = min(end, size - 1)
            status = 206
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "private, max-age=60")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with path.open("rb") as audio:
            audio.seek(start)
            remaining = length
            while remaining:
                chunk = audio.read(min(65536, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def _page(self):
        return r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark"><title>Voice Journal</title>
<style>
:root{font:15px/1.5 Inter,ui-sans-serif,system-ui,sans-serif;color:#e8edf7;background:#0b1020;--panel:#131b2e;--edge:#28344b;--muted:#9aa8be;--accent:#8ba9ff;--green:#69d7ad}
*{box-sizing:border-box}body{margin:0}button,input,select{font:inherit;color:inherit}button,.button{background:#202d47;border:1px solid #334463;border-radius:10px;padding:9px 13px;cursor:pointer}button:hover{border-color:var(--accent)}input,select{background:#0d1527;border:1px solid var(--edge);border-radius:9px;padding:10px}
.wrap{max-width:1450px;margin:auto;padding:26px 24px}.top{display:flex;justify-content:space-between;align-items:center;gap:15px;margin-bottom:20px}.brand{display:flex;align-items:center;gap:12px}.mark{width:42px;height:42px;border-radius:13px;background:linear-gradient(145deg,#8ba9ff,#60d5b2);display:grid;place-items:center;color:#0b1020;font-size:23px;font-weight:800}.brand h1{font-size:21px;margin:0}.sub{color:var(--muted);font-size:13px}.top-controls{display:flex;gap:8px;align-items:center}
.stats{display:grid;grid-template-columns:repeat(5,minmax(120px,1fr));gap:12px;margin:16px 0}.card,.panel{background:var(--panel);border:1px solid var(--edge);border-radius:15px}.stat{padding:14px 16px}.stat strong{font-size:24px;display:block}.stat span,.muted{color:var(--muted);font-size:13px}
.layout{display:grid;grid-template-columns:minmax(290px,380px) minmax(0,1fr);gap:16px;align-items:start}.left{position:sticky;top:14px}.panel{padding:17px;margin-bottom:14px}.panel h2{margin:0 0 12px;font-size:16px}.recordings{max-height:300px;overflow:auto;display:grid;gap:7px}.recording{display:flex;flex-direction:column;text-align:left;width:100%;background:#0e1729}.recording.selected{border-color:var(--accent);box-shadow:0 0 0 1px #8ba9ff44}.recording small{color:var(--muted)}audio{width:100%;margin-top:7px}.playing{color:var(--green);font-size:12px;min-height:20px}
.summary{border-left:3px solid var(--green);padding:3px 0 3px 12px}.summary p{margin:4px 0}.citations{color:var(--muted);font-size:12px}.events{display:grid;gap:7px}.event{padding:9px 10px;background:#0e1729;border-radius:9px}.event b{color:#ffd27b}.speakers{display:grid;gap:9px}.speaker-row{padding:10px;background:#0e1729;border-radius:10px}.speaker-head{display:flex;justify-content:space-between;gap:10px}.pill{border:1px solid var(--edge);border-radius:99px;padding:2px 8px;color:var(--muted);font-size:12px}.metrics{color:var(--muted);font-size:12px;margin-top:5px}.form{display:flex;gap:7px;margin-top:10px}.form input{min-width:0;width:100%}
.transcript-head{display:flex;justify-content:space-between;align-items:center;gap:10px}.transcript{height:min(75vh,850px);overflow:auto;padding-right:4px}.line{padding:12px 13px;margin:7px 0;border-radius:11px;background:#0e1729;border:1px solid transparent;cursor:pointer}.line:hover{border-color:#526b97}.line.active{background:#1b2b47;border-color:var(--accent);box-shadow:inset 3px 0 var(--accent)}.line time{font-variant-numeric:tabular-nums;color:var(--muted);font-size:12px}.line p{margin:5px 0 0}.chip{font-weight:650;font-size:12px}.search-results{display:grid;gap:8px;margin-top:10px}.search-result{padding:9px;background:#0e1729;border-radius:9px}.empty{color:var(--muted);padding:20px;text-align:center}.toggle{display:flex;align-items:center;gap:8px;color:var(--muted);font-size:13px}.toggle input{accent-color:var(--accent)}.foot{color:var(--muted);font-size:12px;text-align:center;padding:18px}
@media(max-width:850px){.wrap{padding:15px}.layout{grid-template-columns:1fr}.left{position:static}.transcript{height:60vh}.stats{grid-template-columns:repeat(2,1fr)}.top{align-items:flex-start}.top-controls{flex-wrap:wrap;justify-content:flex-end}}
@media(max-width:500px){.top{flex-direction:column}.top-controls{justify-content:flex-start}.stats{gap:8px}.stat{padding:11px}.stat strong{font-size:20px}.form{flex-direction:column}}
</style></head><body><main class="wrap">
<header class="top"><div class="brand"><div class="mark">♫</div><div><h1>Voice Journal</h1><div class="sub">Private recordings · dates and times shown in IST</div></div></div>
<div class="top-controls"><label class="sub" for="day">Journal date</label><select id="day"></select><button id="refresh">Refresh</button></div></header>
<div class="stats"><div class="card stat"><strong id="cigarettes">—</strong><span>Cigarettes · room sensor</span></div><div class="card stat"><strong id="speech-count">—</strong><span>Conversation segments</span></div><div class="card stat"><strong id="media-count">—</strong><span>Background media excluded</span></div><div class="card stat"><strong id="speaker-count">—</strong><span>Speakers / guests</span></div><div class="card stat"><strong id="asr-confidence">—</strong><span>Mean ASR confidence</span></div></div>
<div class="layout"><aside class="left">
<section class="panel"><h2>Recordings</h2><div id="recordings" class="recordings"></div><audio id="player" controls preload="metadata"></audio><div id="playback-time" class="playing">Choose a recording to play</div></section>
<section class="panel"><h2>Daily summary</h2><div id="summary" class="summary"></div></section>
<section class="panel"><h2>Models &amp; quality</h2><div id="model-quality" class="metrics"></div></section>
<section class="panel"><h2>Wearable strategy</h2><div id="wearable-status" class="metrics">Loading local enrollment and golden metrics…</div></section>
<section class="panel"><h2>Events</h2><div id="events" class="events"></div></section>
<section class="panel"><h2>Speaker insights</h2><div id="speakers" class="speakers"></div></section>
<section class="panel"><h2>Find in journal</h2><form id="search-form"><input id="search-query" placeholder="Search transcript"><button>Search</button></form><div id="search-results" class="search-results"></div></section>
<section class="panel"><h2>Weekly report</h2><div id="weekly" class="speakers"></div></section>
</aside><section class="panel"><div class="transcript-head"><div><h2 style="margin-bottom:0">Transcript</h2><div class="sub" id="transcript-date"></div></div><label class="toggle"><input id="show-media" type="checkbox"> Show excluded media</label></div><div id="transcript" class="transcript"></div></section></div>
<div class="foot">Stress and emotion are transcript-based estimates, not clinical measurements. Media is kept out of summaries and search.</div></main>
<script>
async function refreshWearableStatus(){const target=document.getElementById("wearable-status");const day=document.getElementById("day").value;try{const response=await fetch("/api/status?date="+encodeURIComponent(day));const data=await response.json();const enrollment=(data.enrollment||[]).map(item=>`${item.name}: ${item.seconds}s / ${item.target_seconds}s${item.complete?" complete":""}`).join(" · ")||"No enrollment status";target.textContent=`${enrollment} · ${data.media_excluded_count||0} media excluded · Golden metrics: ${data.metrics?.status||"not_run"}`;}catch{target.textContent="Wearable status unavailable.";}}
document.getElementById("day").addEventListener("change",refreshWearableStatus);window.addEventListener("load",()=>setTimeout(refreshWearableStatus,500));
</script>
<script>
const $=id=>document.getElementById(id);let state=null,activeRecording=null,rows=[];
const safeText=value=>String(value??"");
function escapeText(value){return safeText(value).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));}
function ist(value,withDate=false){if(!value)return "Time unavailable";let d;if(typeof value==="number")d=new Date(value*1000);else if(/^\d{2}:\d{2}(:\d{2})?$/.test(String(value))){const p=String(value).split(":");return `${p[0]}:${p[1]} IST`;}else d=new Date(value);if(Number.isNaN(d.getTime()))return safeText(value);return new Intl.DateTimeFormat("en-IN",{timeZone:"Asia/Kolkata",...(withDate?{day:"2-digit",month:"short",year:"numeric"}:{}),hour:"2-digit",minute:"2-digit",second:"2-digit",hour12:false}).format(d)+" IST";}
function speakerLabel(label,source){if(source==="media")return "Background media excluded";const s=safeText(label).trim();if(!s||/^(unknown|speaker \?|unidentified|none)$/i.test(s))return "Unidentified speaker";return state?.speaker_names?.[s]||state?.speaker_aliases?.[s]||(/^Speaker\s+(\d+)$/i.test(s)?(Number(s.match(/\d+/)[0])<=2?"Main speaker":`Guest ${Number(s.match(/\d+/)[0])-2}`):s);}
function segmentTime(row){return row.start_ts||row.start||"";}
function toMillis(value){if(value===null||value===undefined)return null;if(typeof value==="number")return value*1000;let d=new Date(value);return Number.isNaN(d.getTime())?null:d.getTime();}
async function loadDays(){const response=await fetch("/api/status");state=await response.json();const select=$("day");select.innerHTML="";for(const day of state.days){const option=document.createElement("option");option.value=day.date;option.textContent=day.date;select.append(option);}if(state.date&&!state.days.some(x=>x.date===state.date)){const option=document.createElement("option");option.value=state.date;option.textContent=state.date;select.prepend(option);}select.value=state.date;await loadDate(state.date);}
async function loadDate(day){const response=await fetch("/api/status?date="+encodeURIComponent(day));state=await response.json();render();}
function render(){const day=state.day||{};rows=state.segments||[];$("transcript-date").textContent=state.date+" · times in IST";$("cigarettes").textContent=day.cigarette_count??0;$("speech-count").textContent=rows.length;$("media-count").textContent=(state.media||[]).length;$("speaker-count").textContent=new Set(rows.map(r=>speakerLabel(r.speaker,r.source_type))).size;$("asr-confidence").textContent=day.asr_confidence==null?"—":`${Math.round(day.asr_confidence*100)}%`;$("model-quality").innerHTML=`Transcript source: <b>${escapeText(day.transcript_source==="colab"?"Colab big-model":day.transcript_source==="local_fallback"?"LOCAL FALLBACK (not Colab)":"not recorded")}</b>${day.colab_status?` · status ${escapeText(day.colab_status)}`:""}${day.retry_count?` · Colab retries ${day.retry_count}`:""}${day.colab_error?`<br>Colab refusal: ${escapeText(day.colab_error)}`:""}<br>ASR: ${escapeText(day.transcription_model||"not recorded")}<br>Summary: ${escapeText(day.summary_model||"not recorded")}<br>${day.asr_confidence_count||0} scored transcript segments.`;
const summary=state.summary;$("summary").innerHTML=summary?`<p>${escapeText(summary.text)}</p><div class="citations">${(summary.citations||[]).map(c=>`${escapeText(c.id)} · ${escapeText(speakerLabel(c.speaker))} · ${escapeText(ist(c.start))}`).join("<br>")}</div>`:`<p class="muted">No grounded summary available yet.</p>`;
const events=state.events||[];$("events").innerHTML=events.length?events.map(e=>{let detail=safeText(e.detail||"");let confidence="";const type=String(e.type).toLowerCase();if(type==="cigarette"||type==="cigarette_near_miss"){try{const sensor=JSON.parse(detail);if(type==="cigarette"){if(Number.isFinite(Number(sensor.confidence)))confidence=` · sensor rule score ${Math.round(Number(sensor.confidence)*100)}%`;detail=`Peak delta ${sensor.peak_delta??"?"} · filtered rise ${sensor.mq_filtered_rise??"?"} · AUC ${sensor.auc_above_25??"?"} · ${sensor.confirmation_rule||"confirmed"} · ${sensor.end_reason||"open"} · ${Number(sensor.duration_min||0).toFixed(1)} min`;}else{detail=`Not counted · peak delta ${sensor.peak_delta??"?"} · filtered rise ${sensor.mq_filtered_rise??"?"} · AUC ${sensor.auc_above_25??"?"} · ${sensor.reason||"near miss"}`;}}catch{}}return `<div class="event"><b>${escapeText(e.type||"Event")}</b> · ${escapeText(ist(e.ts))}${escapeText(confidence)}<div class="muted">${escapeText(detail)}</div></div>`}).join(""):`<div class="muted">No recorded events.</div>`;
const analyses=state.speaker_daily||[];$("speakers").innerHTML=analyses.length?analyses.map(s=>`<div class="speaker-row"><div class="speaker-head"><strong>${escapeText(speakerLabel(s.speaker))}</strong><span class="pill">${escapeText(s.speaking_style||"")}</span></div><div class="metrics">${Number(s.speaking_time_seconds||0).toFixed(0)}s talk · ${s.segment_count||0} turns · ${Number(s.words_per_minute||0).toFixed(0)} words/min<br>Stress estimate ${s.stress_score||0}/100 (${s.stress_count||0} cue turns) · ${escapeText(s.emotion||"neutral")}<br>Emotion cues: ${escapeText(Object.entries(JSON.parse(s.emotion_distribution||"{}")).map(([k,v])=>`${k} ${v}`).join(", ")||"none detected")}<br>${escapeText(s.analysis_basis||"transcript heuristic estimate")}</div><form class="form" data-label="${escapeText(s.speaker_id||s.speaker)}"><input name="name" placeholder="Rename speaker"><button>Save name</button></form></div>`).join(""):`<div class="muted">No speaker metrics yet.</div>`;
renderRecordings();renderTranscript();loadWeekly(state.date);}
function renderRecordings(){const files=state.recordings||[];$("recordings").innerHTML=files.length?files.map(r=>`<button class="recording ${activeRecording?.id===r.id?"selected":""}" data-id="${r.id}">${escapeText(r.name)}<small>${escapeText(ist(r.start,true))} · ${(r.size/1048576).toFixed(1)} MB</small></button>`).join(""):`<div class="empty">No audio files found for this date.</div>`;document.querySelectorAll(".recording").forEach(button=>button.onclick=()=>{activeRecording=files.find(r=>r.id===button.dataset.id);$("player").src=activeRecording.url;$("player").load();$("playback-time").textContent="Ready · "+ist(activeRecording.start,true);renderRecordings();renderTranscript();});}
function renderTranscript(){const includeMedia=$("show-media").checked;let lines=rows.map(r=>({...r,media:false}));if(includeMedia){for(const m of state.media||[])lines.push({...m,start_ts:m.start_ts,end_ts:m.end_ts,source_type:"media",media:true});}lines.sort((a,b)=>String(segmentTime(a)).localeCompare(String(segmentTime(b))));const recordingStart=activeRecording?toMillis(activeRecording.start):null;const duration=Number($("player").duration);const visible=lines.filter(line=>{if(line.media&&!includeMedia)return false;if(line.media||!activeRecording)return true;if(activeRecording.kind==="cleaned"){const start=line.audio_start==null||line.audio_start===""?NaN:Number(line.audio_start);return Number.isFinite(start)&&start>=0&&(!Number.isFinite(duration)||start<=duration);}const lineStart=toMillis(segmentTime(line));if(recordingStart===null||lineStart===null)return true;const lineEnd=toMillis(line.end_ts);return lineStart>=recordingStart-1000&&(!lineEnd||lineEnd<=recordingStart+(Number.isFinite(duration)?duration:86400)*1000+1000);});$("transcript").innerHTML=visible.length?visible.map((line,index)=>`<article class="line" data-index="${index}" data-start="${escapeText(segmentTime(line))}" data-end="${escapeText(line.end_ts||"")}" data-audio-start="${escapeText(line.audio_start??"")}" data-audio-end="${escapeText(line.audio_end??"")}" data-media="${line.media?"1":"0"}"><div><span class="chip">${escapeText(speakerLabel(line.speaker,line.source_type))}</span><time> · ${escapeText(ist(segmentTime(line)))}</time></div><p>${escapeText(line.corrected_text||line.text||"")}</p></article>`).join(""):`<div class="empty">${rows.length?"No lines matched this recording.":"Transcript pending; choose another date or recording."}</div>`;document.querySelectorAll(".line").forEach(line=>line.onclick=()=>seekLine(line));syncHighlight();}
function seekLine(line){if(line.dataset.media==="1")return;if(!activeRecording){$("playback-time").textContent="Choose a recording to seek";return;}const start=activeRecording.kind==="cleaned"?Number(line.dataset.audioStart):(toMillis(line.dataset.start)-toMillis(activeRecording.start))/1000;if(Number.isFinite(start)&&start>=0){$("player").currentTime=start;$("player").play().catch(()=>{});}}
function syncHighlight(){const player=$("player");if(!activeRecording||!Number.isFinite(player.currentTime))return;const elapsed=player.currentTime;const clean=activeRecording.kind==="cleaned";const current=clean?elapsed:(toMillis(activeRecording.start)||0)+elapsed*1000;let active=null;document.querySelectorAll(".line:not([data-media='1'])").forEach(line=>{const rawStart=clean?line.dataset.audioStart:line.dataset.start,rawEnd=clean?line.dataset.audioEnd:line.dataset.end;const start=clean?(rawStart===""?NaN:Number(rawStart)):toMillis(rawStart);const end=clean?(rawEnd===""?NaN:Number(rawEnd)):toMillis(rawEnd);const yes=Number.isFinite(start)&&current>=start&&(!Number.isFinite(end)||current<end);line.classList.toggle("active",yes);if(yes)active=line;});if(active){const box=$("transcript"),top=active.offsetTop-box.offsetTop;if(top<box.scrollTop||top+active.offsetHeight>box.scrollTop+box.clientHeight)active.scrollIntoView({block:"nearest",behavior:"smooth"});if(clean)$("playback-time").textContent=ist(active.dataset.start);}}
async function loadWeekly(day){const response=await fetch("/api/weekly?end="+encodeURIComponent(day));if(!response.ok)return;const report=await response.json();$("weekly").innerHTML=(report.speakers||[]).length?report.speakers.map(s=>`<div class="speaker-row"><strong>${escapeText(speakerLabel(s.speaker))}</strong><span class="pill"> ${escapeText(s.regular_or_guest)}</span><div class="metrics">${Number(s.speaking_time_seconds||0).toFixed(0)}s in ${s.active_days} days · stress ${s.stress_score||0}/100 · ${escapeText(s.emotion||"neutral")}<br>Emotion cues: ${escapeText(JSON.stringify(s.emotion_distribution||{}))} · ${Number(s.words_per_minute||0).toFixed(0)} words/min</div></div>`).join(""):`<div class="muted">No speaker activity in this 7-day window.</div>`;}
async function search(q){const response=await fetch("/api/search?q="+encodeURIComponent(q));const found=await response.json();$("search-results").innerHTML=found.length?found.map(r=>`<div class="search-result"><span class="muted">${escapeText(r.date)} · ${escapeText(ist(r.start))}</span><div>${escapeText(r.text)}</div></div>`).join(""):`<div class="muted">No results found.</div>`;}
$("day").onchange=()=>{activeRecording=null;loadDate($("day").value);};$("refresh").onclick=()=>loadDays();$("show-media").onchange=renderTranscript;$("player").onloadedmetadata=renderTranscript;$("player").ontimeupdate=()=>{syncHighlight();if(activeRecording?.kind!=="cleaned")$("playback-time").textContent=ist((toMillis(activeRecording?.start)||0)/1000+$("player").currentTime,true);};$("search-form").onsubmit=e=>{e.preventDefault();search($("search-query").value);};$("speakers").addEventListener("submit",async e=>{if(!e.target.matches("form"))return;e.preventDefault();const label=e.target.dataset.label,name=e.target.elements.name.value;const body=new URLSearchParams({label,name});await fetch("/speaker",{method:"POST",headers:{"Content-Type":"application/x-www-form-urlencoded"},body});await loadDate(state.date);});loadDays().catch(()=>{$("transcript").innerHTML='<div class="empty">Dashboard data could not be loaded.</div>';});</script></body></html>"""

    def do_POST(self):
        if self.path != "/speaker":
            self.send_error(404)
            return
        length = min(int(self.headers.get("Content-Length", 0)), 4096)
        fields = parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
        label = fields.get("label", [""])[0].strip()
        name = fields.get("name", [""])[0].strip()
        if label and name:
            try:
                from .enrollment import load_enrollment, rename as rename_enrollment
                if label in load_enrollment()["people"]:
                    rename_enrollment(label, name)
            except (OSError, ValueError) as error:
                self.send_error(400, str(error))
                return
            set_speaker_name(label, name)
        self.send_response(303)
        self.send_header("Location", "/")
        self.end_headers()

    def log_message(self, format, *args):
        return


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8896), H).serve_forever()

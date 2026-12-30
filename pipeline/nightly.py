"""Nightly orchestration on HP (03:15 IST timer).

For the finished 13:00-03:00 day: clean chunks locally (VAD + timestamp map),
diarize locally (persistent speakers), extract ESP32 events, and package a
Colab bundle. Cleaned audio is uploaded only to the verified personal Drive;
raw audio is removed only after the remote size check succeeds.
Colab itself needs the user's Gmail login + GPU runtime; this script prepares
the exact bundle and prints the one command to run there. It never fakes a
Colab run and never deletes raw audio without verified Drive upload.
"""
import json, sys, subprocess, tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from .config import RECORDINGS, DATA
from .esp32_events import events_for
IST = timezone(timedelta(hours=5, minutes=30))

def day_window(date):
    start = datetime.fromisoformat(date + "T13:00:00").replace(tzinfo=IST)
    return int(start.timestamp()), int((start + timedelta(hours=14)).timestamp())

def _chunk_start(path):
    sidecar = path.with_suffix(".json")
    if sidecar.exists():
        with sidecar.open() as f:
            stamp = datetime.fromisoformat(json.load(f)["start"])
        return stamp.replace(tzinfo=IST) if stamp.tzinfo is None else stamp
    return datetime.strptime(f"{path.parent.name} {path.stem}", "%Y-%m-%d %H%M%S").replace(tzinfo=IST)

def _day_chunks(date):
    start_ts, end_ts = day_window(date)
    start_date = datetime.fromisoformat(date).date()
    paths = []
    for offset in (0, 1):
        folder = RECORDINGS / (start_date + timedelta(days=offset)).isoformat()
        if folder.exists():
            paths.extend(p for p in folder.glob("*.wav")
                         if start_ts <= _chunk_start(p).timestamp() < end_ts)
    return sorted(paths, key=_chunk_start)

def _concat_audio(paths, destination):
    if not paths:
        return False
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent,
                                     suffix=".txt", delete=False) as listing:
        list_path = Path(listing.name)
        for path in paths:
            escaped = str(path.resolve()).replace("\\", "\\\\").replace("'", "'\\''")
            listing.write(f"file '{escaped}'\n")
    try:
        subprocess.run(["ffmpeg", "-v", "error", "-f", "concat", "-safe", "0",
                        "-i", str(list_path), "-c", "copy", "-y", str(destination)],
                       check=True, capture_output=True, text=True)
    finally:
        list_path.unlink(missing_ok=True)
    return True

def package(date):
    bundle = DATA / "colab-bundles" / date
    bundle.mkdir(parents=True, exist_ok=True)
    s, e = day_window(date)
    esp = events_for(s, e)
    (bundle / "esp32_events.json").write_text(json.dumps(esp, indent=1))
    chunks = _day_chunks(date)
    manifest = {"date": date, "chunks": [str(c) for c in chunks],
                "cleaned": [], "timestamp_map": [], "esp32": esp,
                "clean_errors": [], "diarization_errors": [],
                "drive_uploads": [], "drive_errors": []}
    turns, cleaned_paths, clean_offset = [], [], 0.0
    if chunks:
        from .clean import clean_file
    for chunk in chunks:
        try:
            meta = clean_file(chunk)
            manifest["cleaned"].append(meta)
            cleaned_paths.append(Path(meta["cleaned"]))
            source_start = _chunk_start(chunk).isoformat()
            for entry in meta["segments"]:
                manifest["timestamp_map"].append({
                    **entry,
                    "clean_start": round(clean_offset + entry["clean_start"], 3),
                    "clean_end": round(clean_offset + entry["clean_end"], 3),
                    "source": str(chunk),
                    "source_start": source_start,
                })
            try:
                from .diarize import diarize
                local = diarize(meta["cleaned"])
                for turn in local["turns"]:
                    turns.append({**turn,
                                  "start": round(clean_offset + turn["start"], 2),
                                  "end": round(clean_offset + turn["end"], 2)})
            except Exception as ex:
                manifest["diarization_errors"].append({"chunk": str(chunk), "error": str(ex)})
            try:
                from .drive_upload import upload_and_delete_raw
                manifest["drive_uploads"].append(
                    upload_and_delete_raw(meta["cleaned"], raw=chunk)
                )
            except Exception as ex:
                manifest["drive_errors"].append({"chunk": str(chunk), "error": str(ex)})
            clean_offset += meta["clean_seconds"]
        except Exception as ex:
            manifest["clean_errors"].append({"chunk": str(chunk), "error": str(ex)})

    audio = bundle / "cleaned.mp3"
    if _concat_audio(cleaned_paths, audio):
        manifest["audio"] = str(audio)
    else:
        manifest["audio_error"] = "No cleaned audio was produced"
    diarization = bundle / "diarization.json"
    diarization.write_text(json.dumps({"turns": turns}, indent=1, ensure_ascii=False))
    manifest["diarization"] = str(diarization)
    manifest["colab_command"] = (
        "python colab_pipeline.py --date %s --audio cleaned.mp3 --manifest manifest.json "
        "--esp32 esp32_events.json --diarization diarization.json --out result.json" % date
    )
    (bundle / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False))
    return manifest

def import_result(path):
    from .db import import_colab_result
    return import_colab_result(path)

if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "import":
        print("imported", import_result(sys.argv[2]))
    else:
        date = sys.argv[1] if len(sys.argv) > 1 else (datetime.now(IST) - timedelta(days=1)).strftime("%Y-%m-%d")
        m = package(date)
        print(json.dumps({"date": date, "chunks": len(m["chunks"]),
                          "cleaned": len(m["cleaned"]),
                          "cigarettes": len(m["esp32"]["cigarettes"]),
                          "sleep_periods": len(m["esp32"]["sleep"])}, indent=1))

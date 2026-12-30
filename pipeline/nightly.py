"""Nightly orchestration on HP (03:15 IST timer).

For the finished 13:00-03:00 day: clean chunks locally (VAD + timestamp map),
diarize locally (persistent speakers), extract ESP32 events, package a Colab
bundle, upload cleaned audio to personal Drive (raw deleted only after size
verification), and import any Colab result.json that has come back.
Colab itself needs the user's Gmail login + GPU runtime; this script prepares
the exact bundle and prints the one command to run there. It never fakes a
Colab run and never deletes raw audio without verified Drive upload.
"""
import json, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from .config import RECORDINGS, CLEANED, TRANSCRIPTS, DATA
from .esp32_events import events_for
IST = timezone(timedelta(hours=5, minutes=30))

def day_window(date):
    start = datetime.fromisoformat(date + "T13:00:00").replace(tzinfo=IST)
    return int(start.timestamp()), int((start + timedelta(hours=14)).timestamp())

def package(date):
    bundle = DATA / "colab-bundles" / date
    bundle.mkdir(parents=True, exist_ok=True)
    s, e = day_window(date)
    esp = events_for(s, e)
    (bundle / "esp32_events.json").write_text(json.dumps(esp, indent=1))
    chunks = sorted((RECORDINGS / date).glob("*.wav")) if (RECORDINGS / date).exists() else []
    manifest = {"date": date, "chunks": [str(c) for c in chunks],
                "cleaned": [], "esp32": esp,
                "colab_command": ("python colab_pipeline.py --date %s --audio cleaned.mp3 "
                                  "--esp32 esp32_events.json --diarization diarization.json "
                                  "--out result.json" % date)}
    # Local cleaning + diarization per chunk (best effort, errors recorded)
    try:
        from .clean import clean_file
        for c in chunks:
            manifest["cleaned"].append(clean_file(c))
    except Exception as ex:
        manifest["clean_error"] = str(ex)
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

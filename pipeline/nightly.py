"""Nightly orchestration on HP (03:15 IST timer).

For the finished 13:00-03:00 day: clean chunks locally (VAD + timestamp map),
diarize locally (persistent speakers), extract ESP32 events, and package a
Colab bundle. Cleaned audio is uploaded only to the verified personal Drive;
raw audio is removed only after the remote size check succeeds.
Colab itself needs the user's Gmail login + GPU runtime; this script prepares
the exact bundle and prints the one command to run there. It never fakes a
Colab run and never deletes raw audio without verified Drive upload.
"""
import hashlib, json, sys, subprocess, tempfile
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

def _file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()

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
    cluster_profiles = {}
    for chunk_index, chunk in enumerate(chunks):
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
                profile_source_hash = (
                    _file_sha256(meta["cleaned"])
                    if local.get("cluster_profiles") else None
                )
                for turn in local["turns"]:
                    local_cluster = str(
                        turn.get("cluster_id", turn.get("cluster", turn.get("speaker", "unknown")))
                    )
                    turns.append({**turn,
                                  "cluster_id": f"{chunk_index:04d}:{local_cluster}",
                                  "speaker": "Unknown",
                                  "speaker_role": "unresolved",
                                  "start": round(clean_offset + turn["start"], 2),
                                  "end": round(clean_offset + turn["end"], 2)})
                for cluster, profile in local.get("cluster_profiles", {}).items():
                    cluster_profiles[f"{chunk_index:04d}:{cluster}"] = {
                        **profile,
                        "audio_path": str(meta["cleaned"]),
                        "offset": clean_offset,
                        "local_cluster_id": str(cluster),
                        "source_hash": profile_source_hash,
                    }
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
    from .speakers import save_cluster_profiles
    save_cluster_profiles(date, cluster_profiles, root=DATA / "speaker-clusters")
    manifest["diarization"] = str(diarization)
    manifest["colab_command"] = (
        "python colab_pipeline.py --date %s --audio cleaned.mp3 --manifest manifest.json "
        "--esp32 esp32_events.json --diarization diarization.json --out result.json" % date
    )
    (bundle / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False))
    return manifest

def import_result(path, diarization_path=None, manifest_path=None):
    from .db import import_colab_result
    return import_colab_result(path, diarization_path, manifest_path)

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "import":
        import argparse
        ap = argparse.ArgumentParser(description="Import or reimport a Colab result bundle.")
        ap.add_argument("command", choices=["import"])
        ap.add_argument("result")
        ap.add_argument("--diarization", help="Diarization JSON (defaults to sibling diarization.json)")
        ap.add_argument("--manifest", help="Bundle manifest (defaults to sibling manifest.json)")
        args = ap.parse_args()
        date = import_result(args.result, args.diarization, args.manifest)
        from .analytics import weekly_report
        from .db import init_db
        connection = init_db()
        segments = connection.execute(
            "SELECT speaker, COUNT(*) AS count FROM segments WHERE date=? GROUP BY speaker",
            (date,),
        ).fetchall()
        summary = {
            "imported": date,
            "segments": sum(row["count"] for row in segments),
            "speakers": sorted(row["speaker"] for row in segments
                               if row["speaker"] != "Unknown"),
            "unknown_segments": next((row["count"] for row in segments
                                      if row["speaker"] == "Unknown"), 0),
            "media_segments_removed": connection.execute(
                "SELECT COUNT(*) FROM media_audit WHERE date=?", (date,)
            ).fetchone()[0],
            "daily_analysis": [dict(row) for row in connection.execute(
                "SELECT * FROM speaker_daily WHERE date=? ORDER BY speaker", (date,)
            ).fetchall()],
            "weekly_analysis": weekly_report(connection, date),
        }
        print(json.dumps(summary, ensure_ascii=False))
    elif len(sys.argv) > 1 and sys.argv[1] == "colab-retry":
        # Pipeline-invoked Colab test/retry for one already-packaged date.
        from .colab_runner import run_colab, load_status
        date = sys.argv[2]
        try:
            segments = run_colab(date)
            print(json.dumps({"date": date, "source": "colab",
                              "segments": segments}))
        except Exception as ex:
            print(json.dumps({"date": date, "source": "local_fallback",
                              "colab_error": str(ex)[:1000],
                              "status": load_status().get(date, {})},
                             ensure_ascii=False))
    else:
        date = sys.argv[1] if len(sys.argv) > 1 else (datetime.now(IST) - timedelta(days=1)).strftime("%Y-%m-%d")
        m = package(date)
        # The pipeline invokes Colab itself (free T4 only). If Colab refuses,
        # keep a clearly labelled local fallback and queue a retry next night.
        from .colab_runner import run_colab, pending_dates, record
        result = {"date": date, "chunks": len(m["chunks"]),
                  "cleaned": len(m["cleaned"]),
                  "cigarettes": len(m["esp32"]["cigarettes"]),
                  "sleep_periods": len(m["esp32"]["sleep"])}
        try:
            result["segments"] = run_colab(date)
            result["source"] = "colab"
        except Exception as ex:
            result["source"] = "local_fallback"
            result["colab_error"] = str(ex)[:1000]
            try:
                from .local_fallback import transcribe_bundle
                result["segments"] = transcribe_bundle(date)
                record(date, source="local_fallback",
                       status="local_fallback", error=str(ex)[:1000],
                       segments=result["segments"])
            except Exception as lex:
                result["local_fallback_error"] = str(lex)
        # Retry older pending nights once each; never redo finished Colab nights.
        for pending in pending_dates():
            if pending == date:
                continue
            try:
                run_colab(pending)
                result.setdefault("retried_ok", []).append(pending)
            except Exception:
                result.setdefault("retried_failed", []).append(pending)
        print(json.dumps(result, indent=1, ensure_ascii=False))

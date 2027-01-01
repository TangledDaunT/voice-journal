"""Invoke Google Colab transcription from the nightly pipeline itself.

Free-tier safe: requests only a T4, never a paid/high-mem shape, always stops
the session. On any failure the caller keeps the clearly labelled local
fallback and this module records the exact refusal reason + retry count in
DATA/transcription-status.json and the days table (dashboard-visible).
"""
import json, subprocess, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from .config import DATA

IST = timezone(timedelta(hours=5, minutes=30))
STATUS = DATA / "transcription-status.json"
REPO = Path(__file__).resolve().parents[1]
COLAB = REPO / "venv" / "bin" / "colab"
SESSION = "vj-nightly"

def load_status():
    try:
        return json.loads(STATUS.read_text())
    except Exception:
        return {}

def record(date, **fields):
    status = load_status()
    entry = status.get(date, {"date": date, "retries": 0})
    entry.update(fields)
    entry["last_attempt"] = datetime.now(IST).isoformat(timespec="seconds")
    status[date] = entry
    STATUS.parent.mkdir(parents=True, exist_ok=True)
    STATUS.write_text(json.dumps(status, indent=1, ensure_ascii=False))
    try:
        from .db import init_db
        c = init_db()
        cols = {r["name"] for r in c.execute("PRAGMA table_info(days)")}
        if "transcript_source" in cols:
            c.execute(
                "UPDATE days SET transcript_source=?, colab_status=?, "
                "colab_error=?, retry_count=? WHERE date=?",
                (entry.get("source"), entry.get("status"),
                 entry.get("error"), entry.get("retries", 0), date))
            c.commit()
    except Exception:
        pass
    return entry

def pending_dates():
    return [d for d, e in sorted(load_status().items())
            if e.get("status") in ("local_fallback", "colab_failed")]

def _run(cmd, timeout):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode != 0:
        tail = "\n".join(out.strip().splitlines()[-8:])
        raise RuntimeError(f"{' '.join(cmd[1:3])} failed ({r.returncode}): {tail}")
    return out

def _runner_script(date):
    return f'''
import subprocess, sys, os, glob
subprocess.run(["nvidia-smi","-L"], check=False)
subprocess.run([sys.executable,"-m","pip","install","-q","faster-whisper","av==15.1.0","transformers","accelerate","bitsandbytes","soundfile","nvidia-cublas-cu12","nvidia-cudnn-cu12==9.*"], check=True)
os.makedirs("/content/pipeline", exist_ok=True)
env=dict(os.environ)
libs=glob.glob("/usr/local/lib/python*/dist-packages/nvidia/*/lib")
env["LD_LIBRARY_PATH"]=":".join(libs+[env.get("LD_LIBRARY_PATH","")])
r = subprocess.run([sys.executable,"-m","pipeline.colab_pipeline","--date","{date}",
    "--audio","/content/{date}-cleaned.mp3","--manifest","/content/{date}-manifest.json",
    "--esp32","/content/{date}-esp32.json","--diarization","/content/{date}-diarization.json",
    "--out","/content/{date}-result-colab.json"], cwd="/content", capture_output=True, text=True, env=env)
print(r.stdout[-3000:], flush=True)
print(r.stderr[-3000:], flush=True)
print("COLAB_EXIT", r.returncode, flush=True)
if r.returncode != 0:
    raise SystemExit(r.returncode)
'''

def run_colab(date):
    """Try free Colab T4 for one packaged date. Returns segment count.
    Raises RuntimeError with the exact refusal/failure reason."""
    bundle = DATA / "colab-bundles" / date
    for name in ("cleaned.mp3", "manifest.json", "esp32_events.json", "diarization.json"):
        if not (bundle / name).exists():
            raise RuntimeError(f"bundle missing {name} for {date}")
    entry = load_status().get(date, {})
    retries = int(entry.get("retries", 0)) + 1
    record(date, status="colab_running", retries=retries, error=None)
    runner = bundle / "colab_run.py"
    runner.write_text(_runner_script(date))
    init_py = bundle / "pipeline_init.py"
    init_py.write_text("")
    colab = str(COLAB)
    started = False
    try:
        usage = _run([colab, "usage"], 120)
        balance = usage.strip().splitlines()[0] if usage.strip() else ""
        _run([colab, "new", "-s", SESSION, "--gpu", "T4"], 900)
        started = True
        uploads = [
            (bundle / "cleaned.mp3", f"/content/{date}-cleaned.mp3"),
            (bundle / "manifest.json", f"/content/{date}-manifest.json"),
            (bundle / "esp32_events.json", f"/content/{date}-esp32.json"),
            (bundle / "diarization.json", f"/content/{date}-diarization.json"),
            (REPO / "pipeline" / "colab_pipeline.py", "/content/pipeline/colab_pipeline.py"),
            (init_py, "/content/pipeline/__init__.py"),
        ]
        for local, remote in uploads:
            _run([colab, "upload", "-s", SESSION, str(local), remote], 1800)
        out = _run([colab, "exec", "-s", SESSION, "-f", str(runner),
                    "--timeout", "900"], 7200)
        if "COLAB_EXIT 0" not in out:
            tail = "\n".join(out.strip().splitlines()[-8:])
            raise RuntimeError(f"Colab pipeline did not finish cleanly: {tail}")
        result = bundle / "result-colab.json"
        _run([colab, "download", "-s", SESSION,
              f"/content/{date}-result-colab.json", str(result)], 900)
        data = json.loads(result.read_text())
        segments = len(data.get("segments", []))
        if not segments:
            raise RuntimeError("Colab result had 0 segments")
        from .db import import_colab_result
        import_colab_result(result)
        record(date, source="colab", status="colab_done", error=None,
               segments=segments, balance=balance)
        return segments
    except Exception as ex:
        record(date, source="local_fallback", status="local_fallback",
               error=str(ex)[:1000])
        raise
    finally:
        if started:
            subprocess.run([colab, "stop", "-s", SESSION],
                           capture_output=True, text=True, timeout=300)

if __name__ == "__main__":
    print(run_colab(sys.argv[1]))

"""Upload cleaned audio to PERSONAL Google Drive; delete raw ONLY after verify.

Refuses to run (and never deletes raw) unless the rclone remote exists.
Account must be shreyanshmishra2810@gmail.com; never the work account.
One-time setup on HP:  rclone config  -> new remote named gdrive-personal,
Google Drive, sign in with the personal Gmail in the browser it opens.
"""
import json, subprocess
from pathlib import Path
from .config import DRIVE_REMOTE

def remote_ready():
    try:
        out = subprocess.run(["rclone", "listremotes"], check=True,
                             capture_output=True, text=True).stdout
    except Exception as e:
        return False, f"rclone not usable: {e}"
    name = DRIVE_REMOTE.split(":")[0] + ":"
    if name not in out:
        return False, (f"rclone remote {name} not authorised yet. Run 'rclone config' "
                       "on HP and sign in with shreyanshmishra2810@gmail.com. Raw audio kept.")
    return True, "ok"

def upload_and_delete_raw(cleaned, raw=None):
    ok, why = remote_ready()
    if not ok:
        raise RuntimeError(why)
    cleaned = Path(cleaned)
    subprocess.run(["rclone", "copyto", str(cleaned), f"{DRIVE_REMOTE}/{cleaned.name}"], check=True)
    out = subprocess.run(["rclone", "size", f"{DRIVE_REMOTE}/{cleaned.name}", "--json"],
                         check=True, capture_output=True, text=True).stdout
    remote = json.loads(out)["bytes"]
    if remote != cleaned.stat().st_size:
        raise RuntimeError(f"Drive size mismatch {remote} != {cleaned.stat().st_size}, raw kept")
    deleted = False
    if raw and Path(raw).exists():
        Path(raw).unlink(); deleted = True
    return {"uploaded": cleaned.name, "bytes": remote, "raw_deleted": deleted}

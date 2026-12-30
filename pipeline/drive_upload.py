"""Upload cleaned audio to Google Drive via rclone; delete raw ONLY after verified upload."""
import subprocess,os
from pathlib import Path
from .config import DRIVE_REMOTE
def upload_and_delete_raw(cleaned,raw=None):
    cleaned=Path(cleaned)
    subprocess.run(["rclone","copyto",str(cleaned),f"{DRIVE_REMOTE}/{cleaned.name}"],check=True)
    # verify size on Drive before touching raw
    out=subprocess.run(["rclone","size",f"{DRIVE_REMOTE}/{cleaned.name}","--json"],check=True,capture_output=True,text=True).stdout
    import json; remote=json.loads(out)["bytes"]
    if remote!=cleaned.stat().st_size: raise RuntimeError(f"Drive size mismatch {remote} != {cleaned.stat().st_size}, raw kept")
    if raw and Path(raw).exists(): Path(raw).unlink()
    return {"uploaded":cleaned.name,"bytes":remote,"raw_deleted":bool(raw)}

"""Upload cleaned audio to PERSONAL Google Drive; delete raw ONLY after verify.

Refuses to run (and never deletes raw) unless rclone confirms the expected
personal account and the uploaded file passes a size check.
Account must be shreyanshmishra2810@gmail.com; never the work account.
One-time setup on HP:  rclone config  -> new remote named gdrive-personal,
Google Drive, sign in with the personal Gmail in the browser it opens.
"""
import json, subprocess
from pathlib import Path
from .config import DRIVE_REMOTE

PERSONAL_ACCOUNT = "shreyanshmishra2810@gmail.com"

def remote_ready():
    try:
        out = subprocess.run(["rclone", "listremotes"], check=True,
                             capture_output=True, text=True).stdout
    except Exception:
        return False, "rclone is not usable. Raw audio kept."
    name = DRIVE_REMOTE.split(":")[0] + ":"
    if name not in out:
        return False, (f"rclone remote {name} not configured yet. Run 'rclone config' "
                       f"and authorize {PERSONAL_ACCOUNT}. Raw audio kept.")
    try:
        info = subprocess.run(["rclone", "config", "userinfo", name, "--json"],
                              check=True, capture_output=True, text=True).stdout
        account = next((value for key, value in json.loads(info).items()
                        if key.lower() == "email"), "")
    except Exception:
        return False, f"Could not verify the {PERSONAL_ACCOUNT} Drive account. Raw audio kept."
    if not isinstance(account, str) or account.casefold() != PERSONAL_ACCOUNT.casefold():
        return False, f"Drive account is not verified as {PERSONAL_ACCOUNT}. Raw audio kept."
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

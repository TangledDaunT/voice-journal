import os
from pathlib import Path
DATA=Path(os.environ.get("VJ_DATA",Path.home()/"voice-journal-data"))
MODELS=DATA/"models"; RECORDINGS=DATA/"recordings"; CLEANED=DATA/"cleaned"; TRANSCRIPTS=DATA/"transcripts"
REGISTRY=DATA/"speakers.json"; ESP_DB=Path.home()/"esp32-dashboard"/"data.db"
ENROLLMENT=DATA/"enrollment.json"
START_HOUR=13; END_HOUR=3  # 1 PM to 3 AM IST
DRIVE_REMOTE=os.environ.get("VJ_DRIVE_REMOTE","gdrive-personal:Voice Journal")

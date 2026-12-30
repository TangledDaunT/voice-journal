"""End-to-end per chunk: clean -> diarize+transcribe -> ESP32 events -> Drive -> delete raw."""
import json,sys
from pathlib import Path
from .clean import clean_file
from .transcribe import transcribe
from .esp32_events import events_for
from .drive_upload import upload_and_delete_raw
from .config import TRANSCRIPTS
def process(raw):
    raw=Path(raw); meta=clean_file(raw)
    result=transcribe(meta["cleaned"])
    TRANSCRIPTS.mkdir(parents=True,exist_ok=True)
    out=TRANSCRIPTS/(raw.stem+".json"); out.write_text(json.dumps(result,indent=1,ensure_ascii=False))
    up=upload_and_delete_raw(meta["cleaned"],raw=raw)
    return {"clean":meta,"transcript":str(out),"upload":up}
if __name__=="__main__": print(json.dumps(process(sys.argv[1]),indent=1))

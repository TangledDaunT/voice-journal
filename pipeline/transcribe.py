"""Local transcription (Hindi2Hinglish-Swift) merged with diarization turns."""
import json
from faster_whisper import WhisperModel
from .diarize import diarize
def transcribe(path):
    model=WhisperModel("MSpider3/whisper-hindi2hinglish-swift-ct2",device="cpu",compute_type="int8",cpu_threads=4)
    segs,info=model.transcribe(path,beam_size=1,language="en",condition_on_previous_text=False,vad_filter=True)
    lines=[{"start":round(s.start,2),"end":round(s.end,2),"text":s.text.strip()} for s in segs]
    turns=diarize(path)["turns"]
    for ln in lines:
        best=max(turns,key=lambda t:min(ln["end"],t["end"])-max(ln["start"],t["start"]),default=None)
        ln["speaker"]=best["name"] if best else "Speaker ?"
    return {"file":str(path),"lines":lines,"turns":turns}

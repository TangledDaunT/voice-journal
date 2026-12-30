"""Record condenser mic 13:00-03:00 IST in hourly 16kHz mono chunks."""
import subprocess,time,json
from datetime import datetime,timedelta,timezone
from .config import RECORDINGS,START_HOUR,END_HOUR
IST=timezone(timedelta(hours=5,minutes=30))
def in_window(now=None):
    h=(now or datetime.now(IST)).hour
    return h>=START_HOUR or h<END_HOUR
def chunk_path(now):
    d=RECORDINGS/now.strftime("%Y-%m-%d"); d.mkdir(parents=True,exist_ok=True)
    return d/(now.strftime("%H%M%S")+".wav")
def record_chunk(seconds=3600):
    now=datetime.now(IST); out=chunk_path(now)
    # parec: PipeWire default source = condenser mic on analog input
    raw=subprocess.Popen(["parec","--rate=16000","--channels=1","--format=s16le","--latency-msec=20"],stdout=subprocess.PIPE)
    ff=subprocess.Popen(["ffmpeg","-y","-f","s16le","-ar","16000","-ac","1","-i","-","-t",str(seconds),str(out)],stdin=raw.stdout,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    ff.wait(); raw.terminate()
    meta={"file":str(out),"start":now.isoformat(),"seconds":seconds}
    out.with_suffix(".json").write_text(json.dumps(meta,indent=1)); return meta
def main():
    while True:
        if in_window():
            now=datetime.now(IST)
            # align to next hour, cap at window end 03:00
            secs=3600-now.minute*60-now.second
            if now.hour==2: secs=min(secs,3600-now.minute*60-now.second)
            print(record_chunk(max(60,secs)),flush=True)
        else:
            time.sleep(60)
if __name__=="__main__": main()

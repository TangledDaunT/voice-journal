"""ESP32 events from dashboard SQLite: cigarette sensor rises, sleep, presence."""
import sqlite3
from collections import deque
from datetime import datetime,timedelta,timezone
from .config import ESP_DB
IST=timezone(timedelta(hours=5,minutes=30))
CIG_DELTA=55
CIG_END_DELTA=35
CIG_ROLLING_WINDOW_SECONDS=60
CIG_ROLLING_MEAN_THRESHOLD=45
CIG_MIN_SUSTAINED_SECONDS=30
CIG_MIN_SAMPLES=3
CIG_MAX_SAMPLE_GAP_SECONDS=90
CIG_REFRACTORY_SECONDS=7*60
CIG_LOW_PEAK_CONFIDENCE_MAX=0.65
def samples(start_ts,end_ts):
    con=sqlite3.connect(ESP_DB); con.row_factory=sqlite3.Row
    rows=con.execute("SELECT * FROM samples WHERE ts BETWEEN ? AND ? ORDER BY ts",(start_ts,end_ts)).fetchall()
    con.close(); return [dict(r) for r in rows]
def cigarettes(rows):
    events=[]; cur=None; above_since=None; recovery_since=None; refractory_until=0
    pending_peak_delta=0; pending_peak_mq=0
    previous_ts=None
    window=deque()
    window_total=0
    for r in rows:
        ts=r["ts"]
        d=r["mq_delta"] or 0
        if previous_ts is not None and ts-previous_ts>CIG_MAX_SAMPLE_GAP_SECONDS:
            cur=None; above_since=None; recovery_since=None
            pending_peak_delta=0; pending_peak_mq=0
            window.clear(); window_total=0
        previous_ts=ts
        if ts<refractory_until:
            window.clear(); window_total=0
            continue
        window.append((ts,d,r["mq"] or 0))
        window_total+=d
        while window and ts-window[0][0]>CIG_ROLLING_WINDOW_SECONDS:
            _, expired_delta, _=window.popleft()
            window_total-=expired_delta
        window_mean=window_total/len(window)
        window_peak=max(sample[1] for sample in window)
        if cur is None:
            if window_mean>=CIG_ROLLING_MEAN_THRESHOLD:
                if above_since is None:
                    above_since=ts
                    pending_peak_delta=window_peak
                    pending_peak_mq=max(sample[2] for sample in window)
                pending_peak_delta=max(pending_peak_delta,window_peak)
                pending_peak_mq=max(pending_peak_mq,max(sample[2] for sample in window))
                if (ts-above_since>=CIG_MIN_SUSTAINED_SECONDS
                        and len(window)>=CIG_MIN_SAMPLES
                        and pending_peak_delta>=CIG_DELTA):
                    cur={"type":"cigarette","start":above_since,
                         "peak_delta":pending_peak_delta,"peak_mq":pending_peak_mq}
                    recovery_since=None
            else:
                above_since=None; pending_peak_delta=0; pending_peak_mq=0
        else:
            cur["peak_delta"]=max(cur["peak_delta"],d); cur["peak_mq"]=max(cur["peak_mq"],r["mq"] or 0)
            if window_mean<CIG_END_DELTA:
                if recovery_since is None:
                    recovery_since=ts
                if (ts-recovery_since>=CIG_MIN_SUSTAINED_SECONDS
                        and len(window)>=CIG_MIN_SAMPLES):
                    cur["end"]=recovery_since
                    cur["duration_min"]=round((cur["end"]-cur["start"])/60,1)
                    confidence=min(
                        0.99,
                        0.55
                        + min(0.20, max(0, cur["peak_delta"]-CIG_DELTA) / 100)
                        + min(0.20, max(0, (cur["end"]-cur["start"]
                                            - CIG_MIN_SUSTAINED_SECONDS)) / 300),
                    )
                    if cur["peak_delta"]<=65:
                        confidence=min(confidence,CIG_LOW_PEAK_CONFIDENCE_MAX)
                    cur["confidence"]=round(confidence,2)
                    events.append(cur); cur=None; above_since=None; recovery_since=None
                    pending_peak_delta=0; pending_peak_mq=0
                    refractory_until=ts+CIG_REFRACTORY_SECONDS
            else:
                recovery_since=None
    for e in events:
        e["start_iso"]=datetime.fromtimestamp(e["start"],IST).isoformat()
        e["end_iso"]=datetime.fromtimestamp(e["end"],IST).isoformat()
    return events
def sleep_periods(rows,min_minutes=45):
    """Dark + no motion + sustained = likely sleep."""
    periods=[]; start=None
    for r in rows:
        quiet=(r["ch0"] or 0)<=2 and not r["motion"]
        if quiet and start is None: start=r["ts"]
        if not quiet and start is not None:
            if r["ts"]-start>=min_minutes*60:
                periods.append({"type":"likely_sleep","start":start,"end":r["ts"],
                    "start_iso":datetime.fromtimestamp(start,IST).isoformat(),
                    "end_iso":datetime.fromtimestamp(r["ts"],IST).isoformat()})
            start=None
    if start is not None and rows and rows[-1]["ts"]-start>=min_minutes*60:
        periods.append({"type":"likely_sleep","start":start,"end":rows[-1]["ts"],"start_iso":datetime.fromtimestamp(start,IST).isoformat(),"end_iso":datetime.fromtimestamp(rows[-1]["ts"],IST).isoformat()})
    return periods
def events_for(start_ts,end_ts):
    rows=samples(start_ts,end_ts)
    return {"cigarettes":cigarettes(rows),"sleep":sleep_periods(rows),"samples":len(rows)}

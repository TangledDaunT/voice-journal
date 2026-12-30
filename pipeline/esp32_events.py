"""ESP32 events from dashboard SQLite: cigarettes (fixed threshold), sleep, presence."""
import sqlite3
from datetime import datetime,timedelta,timezone
from .config import ESP_DB
IST=timezone(timedelta(hours=5,minutes=30))
CIG_DELTA=70      # was 150: real cigarette peaked at delta 107 on 2026-12-30, was missed
CIG_END_DELTA=35
CIG_MIN_SUSTAINED_SECONDS=30
CIG_REFRACTORY_SECONDS=7*60
def samples(start_ts,end_ts):
    con=sqlite3.connect(ESP_DB); con.row_factory=sqlite3.Row
    rows=con.execute("SELECT * FROM samples WHERE ts BETWEEN ? AND ? ORDER BY ts",(start_ts,end_ts)).fetchall()
    con.close(); return [dict(r) for r in rows]
def cigarettes(rows):
    events=[]; cur=None; above_since=None; refractory_until=0
    pending_peak_delta=0; pending_peak_mq=0
    for r in rows:
        ts=r["ts"]
        d=r["mq_delta"] or 0
        if cur is None:
            if ts<refractory_until:
                continue
            if d>=CIG_DELTA:
                if above_since is None:
                    above_since=ts
                    pending_peak_delta=d
                    pending_peak_mq=r["mq"] or 0
                else:
                    pending_peak_delta=max(pending_peak_delta,d)
                    pending_peak_mq=max(pending_peak_mq,r["mq"] or 0)
                if ts-above_since>=CIG_MIN_SUSTAINED_SECONDS:
                    cur={"type":"cigarette","start":above_since,
                         "peak_delta":pending_peak_delta,"peak_mq":pending_peak_mq}
            else:
                above_since=None; pending_peak_delta=0; pending_peak_mq=0
        else:
            cur["peak_delta"]=max(cur["peak_delta"],d); cur["peak_mq"]=max(cur["peak_mq"],r["mq"] or 0)
            if d<CIG_END_DELTA:
                cur["end"]=ts; cur["duration_min"]=round((cur["end"]-cur["start"])/60,1)
                events.append(cur); cur=None; above_since=None
                refractory_until=ts+CIG_REFRACTORY_SECONDS
    if cur:
        cur["end"]=rows[-1]["ts"] if rows else cur["start"]
        cur["duration_min"]=round((cur["end"]-cur["start"])/60,1)
        events.append(cur)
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

from pipeline.esp32_events import cigarettes,sleep_periods
from pipeline.recorder import in_window,chunk_seconds
from datetime import datetime,timezone,timedelta
IST=timezone(timedelta(hours=5,minutes=30))
def test_window():
    assert in_window(datetime(2026,12,30,14,0,tzinfo=IST))
    assert in_window(datetime(2026,12,30,2,0,tzinfo=IST))
    assert not in_window(datetime(2026,12,30,8,0,tzinfo=IST))
def test_last_recording_chunk_stops_at_three():
    assert chunk_seconds(datetime(2026,12,30,2,59,30,tzinfo=IST))==30
    assert chunk_seconds(datetime(2026,12,30,13,0,tzinfo=IST))==3600
def test_cigarette_threshold_70():
    rows=[{"ts":i*10,"mq_delta":107 if 10<=i<30 else 0,"mq":2800,"ch0":0,"motion":0} for i in range(60)]
    ev=cigarettes(rows); assert len(ev)==1 and ev[0]["peak_delta"]==107
def test_sleep():
    rows=[{"ts":i*60,"mq_delta":0,"mq":2500,"ch0":0,"motion":0} for i in range(120)]
    assert len(sleep_periods(rows))==1

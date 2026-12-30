import os,json,tempfile
os.environ["VOICE_JOURNAL_DB"]=tempfile.mktemp(suffix=".db")
from pipeline.db import import_colab_result,set_speaker_name,init_db
def test_import_and_rename(tmp_path):
 p=tmp_path/"r.json"; p.write_text(json.dumps({"date":"2026-12-30","cigarette_count":1,"llm_output":"ok","segments":[{"start":"14:00","end":"14:01","speaker":"Speaker 1","text":"hello"}],"events":[{"ts":"14:56","type":"cigarette","detail":"mq spike"}]}))
 assert import_colab_result(p)=="2026-12-30"; assert import_colab_result(p)=="2026-12-30"
 set_speaker_name("Speaker 1","Shreyansh")
 c=init_db(); assert c.execute("SELECT name FROM speakers").fetchone()[0]=="Shreyansh"
 assert c.execute("SELECT cigarette_count FROM days").fetchone()[0]==1
 assert c.execute("SELECT COUNT(*) FROM segments").fetchone()[0]==1
 assert c.execute("SELECT COUNT(*) FROM events").fetchone()[0]==1

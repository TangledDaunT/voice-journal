# Voice journal system (2026-12-30)

Architecture decision: **hybrid local + Colab**.
- HP laptop (i3-7100U, 7.7GB): recording 13:00-03:00 IST hourly chunks, Silero VAD
  cleaning with timestamp map, sherpa-onnx diarization (pyannote segmentation +
  ERes2Net embeddings, CPU), persistent speaker registry (`speakers.json`),
  Hindi2Hinglish-Swift transcription, ESP32 event extraction.
- Google Colab (GPU): Whisper large-v3, pyannote refinement, Qwen2.5-7B-Instruct
  correction/understanding with ESP32 context. These do not fit the HP.
- Speaker identity: cluster embedding matched by cosine similarity to registry;
  `pipeline.speakers.name_speaker("Speaker 1","Shreyansh")` once, remembered after.
- Cleaned audio -> Google Drive (rclone remote `gdrive-personal:Voice Journal`,
  account shreyanshmishra2810@gmail.com); raw deleted only after size-verified upload.
- Cigarette detection: delta >=70 sustained 30s (was 150; real cigarette 2026-12-30
  14:56 peaked delta 107 and was missed), end delta <35.
- Sleep: dark (ch0<=2) + no motion >=45min.
Parameters tracked: sleep/wake, cigarettes (time/duration/peak/clear-up), presence,
conversation time/topics, speakers present, light usage, air-quality trend.


## Dashboard and database (2026-12-30)
- Dashboard: http://192.168.1.28:8896/ and http://100.99.161.57:8896/ (HP local network / Tailscale), systemd user service voice-journal-dashboard.
- DB: ~/voice-journal-data/voice_journal.db tables days, segments, events, speakers, recordings. Speaker rename in dashboard persists label to name (Shreyansh/Shivangi later).
- Colab flow: cleaned audio + ESP32 events JSON go to Google Colab, pipeline/colab_pipeline.py runs Whisper large-v3 + Qwen2.5-7B, result JSON imported with pipeline.db.import_colab_result into DB, dashboard shows it.
- Cleaned audio to personal Drive shreyanshmishra2810@gmail.com via rclone remote gdrive-personal, raw deleted only after size verify. Blocker: that remote still needs user authorisation on HP.
- Open questions: Colab account/auth method to automate, Drive authorisation, speaker naming once diarization labels seen, retention period for cleaned audio.

## Full spec implementation (2026-12-30 evening)
- Copilot CLI was launched inside ~/voice-journal with the full spec; it returned
  "You have exceeded your monthly quota" with 0 changes, so implementation was
  completed directly in this repo and verified by tests. Rerun Copilot after quota reset if desired.
- Nightly: deploy/voice-journal-nightly.timer 03:15 IST runs pipeline.nightly:
  local VAD clean + timestamp map, ESP32 events, Colab bundle in
  ~/voice-journal-data/colab-bundles/<date>/.
- Colab: colab/voice_journal_daily.ipynb (GPU accelerator metadata, T4) runs the
  same pipeline/colab_pipeline.py daily: Whisper large-v3 float16 word timestamps,
  local diarization merged by overlap, Qwen2.5-7B-Instruct structured JSON
  (summary, corrected segments, cigarette count, sleep, events). User signs in
  with personal Gmail and selects NVIDIA GPU runtime; script exits clearly if no CUDA.
- Embeddings/vector DB: pipeline/embeddings.py, multilingual MiniLM when available,
  hashing fallback offline; vectors in SQLite embeddings table, dashboard /api/search.
- Drive guard: pipeline/drive_upload.py refuses and keeps raw until rclone remote
  gdrive-personal is authorised with shreyanshmishra2810@gmail.com; size-verified
  upload before any raw deletion. Never work account.
- Dashboard: http://192.168.1.28:8896/ LAN, http://100.99.161.57:8896/ Tailscale.

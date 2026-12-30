# Voice journal system (2026-12-30)

Architecture decision: **hybrid local + Colab**.
- HP laptop (i3-7100U, 7.7GB): recording 13:00-03:00 IST hourly chunks, Silero VAD
  cleaning with timestamp map, sherpa-onnx diarization (pyannote segmentation +
  ERes2Net embeddings, CPU), persistent speaker registry (`speakers.json`),
  Hindi2Hinglish-Swift transcription, ESP32 event extraction.
- Google Colab (T4 target): faster-whisper large-v3 supplies segment timestamps,
  confidence, English recognition, and fallback; Hindi/Hinglish spans are
  refined by the ungated Apache-2.0 `Trelis/whisper-hinglish-preview` using
  Transformers fp16/SDPA and script-appropriate Whisper prompt tokens.
  Grounded Qwen summarization prefers Qwen3-14B-AWQ with native AWQ loading and
  falls back to Qwen2.5-7B only for a logged CUDA OOM. These do not fit the HP.
- Speaker identity: cluster embedding matched by cosine similarity to registry;
  `pipeline.speakers.name_speaker("Speaker 1","Shreyansh")` once, remembered after.
- Cleaned audio -> Google Drive (rclone remote `gdrive-personal:Voice Journal`,
  account shreyanshmishra2810@gmail.com); raw deleted only after size-verified upload.
- Cigarette detection: peak delta >=55 and a 60s rolling mean >=45 sustained
  for 30s (no sample gap over 90s), recovery below rolling mean 35 sustained
  for 30s, peak/clear-up tracking, and a 7-minute refractory interval. Events
  also carry a heuristic sensor rule score; it is not a calibrated probability.
- Sleep: dark (ch0<=2) + no motion >=45min.
Parameters tracked: sleep/wake, cigarettes (time/duration/peak/clear-up), presence,
conversation time/topics, speakers present, light usage, air-quality trend.


## Dashboard and database (2026-12-30)
- Dashboard: http://192.168.1.28:8896/ and http://100.99.161.57:8896/ (HP local network / Tailscale), systemd user service voice-journal-dashboard.
- DB: ~/voice-journal-data/voice_journal.db tables days, segments, events, speakers, recordings. Speaker rename in dashboard persists label to name (Shreyansh/Shivangi later).
- Colab flow: cleaned audio + ESP32 events JSON go to Google Colab,
  `pipeline/colab_pipeline.py` filters media before grounded summarization,
  uses faster-whisper large-v3 as timing/confidence baseline and fallback, with
  Trelis/whisper-hinglish-preview for all Hindi-detected segments and segments
  below 0.75 confidence (including English-translated low-confidence results),
  then imports citation-backed results and model metadata into SQLite.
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
  same pipeline/colab_pipeline.py when manually started. ASR unloads before the
  preferred Qwen3-14B-AWQ summary model; Qwen2.5-7B-Instruct is only a fallback
  after a logged CUDA OOM. Install AutoAWQ first and reinstall Transformers
  >=4.51 afterwards because AutoAWQ pins an older Transformers version.
  Summary prose is never treated as evidence: imported daily summaries are
  rebuilt deterministically from retained speech and recorded ESP32 events.
  User signs in with personal Gmail and selects NVIDIA GPU runtime; script exits
  clearly if no CUDA. Do not start a Colab job as part of local dashboard work.
- Embeddings/vector DB: pipeline/embeddings.py, multilingual MiniLM when available,
  hashing fallback offline; vectors in SQLite embeddings table, dashboard /api/search.
- Drive guard: pipeline/drive_upload.py refuses and keeps raw until rclone remote
  gdrive-personal is authorised with shreyanshmishra2810@gmail.com; size-verified
  upload before any raw deletion. Never work account.
- Dashboard: http://192.168.1.28:8896/ LAN, http://100.99.161.57:8896/ Tailscale.
- Data quality, media filtering, summary grounding, model evaluation, and stress
  estimate limitations: [DATA_QUALITY_PLAN.md](DATA_QUALITY_PLAN.md).

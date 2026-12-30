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

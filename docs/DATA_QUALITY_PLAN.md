# Voice Journal data quality and dashboard plan

## Current safeguards

- The dashboard is date-first and responsive. Recordings are listed from the
  recordings tree and the database, streamed with HTTP byte ranges, and paired
  with transcript lines. Original audio seeks by recorded timestamp; cleaned
  daily audio seeks by its clean-audio offset. Playback highlights and scrolls
  the active line. Transcript and event clocks are rendered in `Asia/Kolkata`.
- Conversation segments are stored separately from media-audit entries.
  Excluded media is hidden by default and can be inspected with an explicit
  toggle. Media is omitted from summaries, speaker analytics, and embeddings.
- Imports migrate older SQLite databases in place. Unknown diarization is shown
  as “Unidentified speaker”; the two configured primary labels can be renamed,
  and excess clusters are capped instead of becoming dozens of fake speakers.
- The daily summary is regenerated from retained speech plus recorded sensor
  events. Its structured `summary_json` contains segment/event citations. It
  never treats an LLM narrative as evidence, and explicitly abstains when no
  reliable conversation remains. Cigarette counts and times come from ESP32
  event records when present.
- Daily/weekly speaker reports include talk time, turn count, words/minute,
  emotion cue counts, and a 0–100 stress-cue estimate. These are transcript
  heuristics, not clinical or acoustic measurements; no pitch/energy signal is
  claimed when it was not measured.
- The ESP32 cigarette detector keeps the existing `delta >= 70` threshold,
  requires 30 seconds sustained above threshold, closes below delta 35, tracks
  peak/clear-up, and applies a 7-minute refractory period. Baseline samples
  must remain frozen during an event; recalibration must happen only between
  events, not during smoke exposure.

## Model choices and rollout

The current Whisper large-v3 Hindi benchmark is about 26.8% WER in the Vaani
comparison. Candidate Hindi recognizers to evaluate are AI4Bharat
IndicConformer 600M (about 13.2% WER in that comparison; gated access and MIT
license), IndicWhisper, and BharatGen Shrutam-2 (about 17.4%). The implementation
keeps Whisper large-v3 for English/Hinglish and fallback, and offers an
opt-in, per-span IndicConformer pass (`VJ_INDICCONFORMER_ENABLED=1`) for Hindi.
The benchmark figures are not a guarantee for this microphone or code-switching
data. Before making it the unconditional default, evaluate a local Hindi,
English, and Hinglish golden set, including confidence/recognition failures.

For summaries, prefer Qwen3-14B-AWQ on a 16GB T4 (approximately 9–11GB model
memory) only after ASR has been unloaded. Set `VJ_SUMMARY_MODEL` to select a
different checkpoint; the fallback remains Qwen2.5-7B-Instruct. Summary prompts
must use retained non-media segment IDs and ESP32 event records only, return
structured JSON, cite source segment IDs/times, and abstain rather than infer
travel, locations, mountains, or events from a video. The persisted dashboard
summary is deterministic and citation-backed even if model prose is poor.

## Follow-up measurement

1. Review the filtered-media audit for false exclusions and missed TV/reel/game
   speech. Transcript cues are deliberately conservative; uncertain speech is
   retained. Add an audio-source model only after measuring false-positive
   rates against labeled household audio.
2. Compare candidate Hindi models on the same golden set and report WER by
   Hindi, English, and code-switched utterances, plus latency and peak GPU
   memory. Keep the current fallback available.
3. Validate speaker assignments against labeled Shreyansh/Shivangi samples.
   Keep guest labels provisional and merge only sustained, sufficiently similar
   embeddings; do not promote tiny clusters to new people.
4. Verify the sensor baseline and the two-event count against raw ESP32 samples
   before changing calibration, duration, or refractory constants.
5. Add pitch/energy stress features only when the relevant measurements are
   captured with enough quality and per-speaker attribution. Continue labelling
   transcript-only stress/emotion as estimates.

No Colab job is launched by this implementation.

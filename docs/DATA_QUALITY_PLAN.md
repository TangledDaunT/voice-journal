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
  excess clusters are merged/capped at four named speakers (two primary plus
  guests), and unmatched speech is stored as `Unknown`, not `Speaker ?`.
- The daily summary is regenerated from retained speech plus recorded sensor
  events. Its structured `summary_json` contains segment/event citations. It
  never treats an LLM narrative as evidence, and explicitly abstains when no
  reliable conversation remains. Cigarette counts and times come from ESP32
  event records when present.
- Daily/weekly speaker reports include talk time, turn count, words/minute,
  emotion cue counts, and a 0–100 stress-cue estimate. These are transcript
  heuristics, not clinical or acoustic measurements; no pitch/energy signal is
  claimed when it was not measured.
- The dashboard displays transcription/summary model names, mean retained ASR
  confidence, and the cigarette detector's heuristic rule score when present.
- The ESP32 cigarette detector requires peak `delta >= 55` and a 60-second
  rolling mean `>= 45` sustained for 30 seconds (no sample gap over 90 seconds).
  It closes only after the rolling mean remains below 35 for 30 seconds, tracks
  peak/clear-up, and applies a 7-minute refractory period. It reports an
  uncalibrated sensor rule score, not a probabilistic confidence. Baseline samples
  must remain frozen during an event; recalibration must happen only between
  events, not during smoke exposure.

## Model choices and rollout

The current Colab path first obtains timestamps and confidence from
faster-whisper large-v3. It refines every segment when Whisper detects Hindi,
and otherwise refines individual segments with confidence below 0.75 or
Hindi/Hinglish text cues. This includes low-confidence English translations
with no visible Hinglish cues. Refinement uses the ungated, Apache-2.0
[Trelis Whisper Hinglish preview](https://huggingface.co/Trelis/whisper-hinglish-preview)
through Transformers in fp16 with SDPA on the T4. Hinglish prompts include its
`<|mixedcode|>` token; pure-Hindi prompts omit it. The model card reports 13.67%
WER on CoSHE-500 conversational code-switching versus 29.74% for Whisper
large-v3 under its script-safe normalizer. These are research-preview benchmark
results, not a household-audio accuracy guarantee. On adapter errors the
failure is logged and the large-v3 transcript is retained. Refined text
inherits large-v3 segment timing and confidence; confidence is not recalculated
for adapter output. Neither this adapter nor Qwen3 AWQ has been run on this
repository's T4 runtime yet.

For summaries, the code prefers [Qwen3-14B-AWQ](https://huggingface.co/Qwen/Qwen3-14B-AWQ)
after ASR has been unloaded. The checkpoint has native AWQ 4-bit quantization;
do not apply bitsandbytes quantization to it. The model's published config has
`modules_to_not_convert: null`; loading explicitly supplies the AWQ values and
an empty module list. Qwen's model card requires Transformers >=4.51.0, while
AutoAWQ installation may downgrade Transformers, so the Colab setup reinstalls
the compatible Transformers version afterwards. Qwen2.5-7B-Instruct fallback
is used only after a logged CUDA OOM; other failures propagate. T4 fit and
latency remain unverified here. Summary prompts must use retained non-media
segment IDs and ESP32 event records only, return structured JSON, cite source
segment IDs/times, and abstain rather than infer events from a video. The
persisted dashboard summary is deterministic and citation-backed even if model
prose is poor.

## Follow-up measurement

1. Review the filtered-media audit for false exclusions and missed TV/reel/movie
   or documentary narration. Context windows add dinosaur/paleontology cues;
   Hindi/Hinglish household speech remains an explicit keep signal.
2. Compare Hindi recognizers on the same golden set and report WER by
   Hindi, English, and code-switched utterances, plus latency and peak GPU
   memory. Keep the current fallback available.
3. Validate speaker assignments against labeled Shreyansh/Shivangi samples.
   Keep guest labels provisional and merge only sustained, sufficiently similar
   embeddings; do not promote tiny clusters to new people.
4. Verify the two reported delta-55-to-62 events and sensor baseline against raw
   ESP32 samples before changing calibration, duration, or refractory constants.
5. Add pitch/energy stress features only when the relevant measurements are
   captured with enough quality and per-speaker attribution. Continue labelling
   transcript-only stress/emotion as estimates.

No Colab job is launched by this implementation.

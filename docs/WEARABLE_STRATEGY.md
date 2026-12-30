# Wearable-strategy implementation

The implementation adds local enrollment, enrollment-aware speaker assignment,
a conservative pre-ASR media gate, declarative Hindi ASR routing, daily/weekly
summary tiers, a dependency-free golden-set evaluator, and dashboard status
fields. Raw audio remains untouched; no model is downloaded by these features.

## Enroll the two regular speakers

Record in a quiet room with no music or other speakers. Use a normal voice and
read, count, or chat using a natural Hindi+English mix for **90 seconds per
person**:

```bash
python -m pipeline.enrollment record Shreyansh --seconds 90
python -m pipeline.enrollment record Shivangi --seconds 90
python -m pipeline.enrollment status
```

Enrollment recordings are retained under `~/voice-journal-data/enrollment/`.
To use an existing recording without deleting or changing it:

```bash
python -m pipeline.enrollment enroll-file Shreyansh /path/to/shreyansh.wav
python -m pipeline.enrollment enroll-file Shivangi /path/to/shivangi.wav
```

Enroll-file requires 60 seconds by default; `--allow-short` explicitly
overrides that minimum. Aim for 90 seconds of clean speech. The recordings have
not yet been made, so enrollment is currently incomplete.

## Speaker prior and media handling

An enrolled match at cosine similarity 0.62 or higher is named directly.
Unmatched clusters merge at cosine similarity 0.72, fill at most two substantial
(20-second) real-speaker slots, and become guests only after 60 seconds of
sustained speech. Smaller clusters are Media/Noise. The audio media gate only
excludes with strong combined evidence and always keeps a strong near-speech or
enrolled voice match. Exclusions are audited with `pre_asr` or `post_asr` stage;
only kept speech reaches ASR-derived summary lines.

## Summary tiers and ASR plan

Daily grounded summaries use Qwen2.5-7B-Instruct and validated segment
citations. Weekly deep reports use Qwen3-14B-AWQ and fall back to the daily
model on CUDA OOM. Hindi/Indic model access and routing details are in
[HINDI_ASR_PLAN.md](HINDI_ASR_PLAN.md). IndicConformer remains gated pending
model access; Whisper large-v3 stays runnable by default.

## Golden-set workflow

Hand-label about 30 minutes across varied ordinary conversation and played
media. Include words, speaker turns (including `Media/Noise`), media spans, and
cigarette event times. Store paired JSONL gold and prediction records using the
format in [eval/golden/README.md](../eval/golden/README.md), then run:

```bash
python -m pipeline.golden_metrics eval/golden/sample_golden.jsonl \
  eval/golden/sample_predictions.jsonl --out eval/golden/metrics.json
```

The evaluator reports WER, duration-weighted speaker error, media
precision/recall/F1, and cigarette count/event precision/recall. The dashboard
shows the latest metrics when `eval/golden/metrics.json` or
`~/voice-journal-data/golden_metrics.json` exists.

## Blockers

- Enrollment recordings for Shreyansh and Shivangi are still needed.
- IndicConformer access must be requested and granted before the gated route can
  run in Colab.

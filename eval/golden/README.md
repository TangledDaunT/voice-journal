# Golden-set labeling and format

Hand-label approximately 30 minutes spanning both regular speakers, guests,
quiet speech, and played music/TV/movie/game audio. Use `Media/Noise` as the
speaker label for non-person audio. Record a normalized transcript, time-bounded
speaker turns, media labels/spans, and cigarette event times. Keep all source
audio local; only JSONL annotations and predictions are needed by the evaluator.

Each line in the gold and prediction files is one matching recording/day. The
files must have the same number of records and the same order. Records use:

```json
{
  "text": "spoken words here",
  "turns": [{"start": 0.0, "end": 2.0, "speaker": "Shreyansh"}],
  "media": [
    {"start": 2.0, "end": 4.0, "is_media": false},
    {"start": 5.0, "end": 8.0, "is_media": true}
  ],
  "cigarette_count": 1,
  "cigarette_events": [{"time": 120.0}]
}
```

`media` is a deterministic sequence of corresponding labeled/predicted spans;
each span's `is_media` field identifies played media. Boolean labels are also
accepted. Either `cigarette_count` or `cigarette_events` may be used; event
matching defaults to a 120-second tolerance and can be overridden with
`event_tolerance_seconds` on a paired record. Speaker error is aligned by
overlapping turn duration and is invariant to arbitrary speaker IDs. WER is
lowercased and punctuation-stripped.

Run the bundled example:

```bash
python -m pipeline.golden_metrics eval/golden/sample_golden.jsonl \
  eval/golden/sample_predictions.jsonl
```

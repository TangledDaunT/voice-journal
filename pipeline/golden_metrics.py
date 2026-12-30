"""Dependency-free metrics for manually labeled golden voice-journal sets."""
import argparse
import itertools
import json
from datetime import datetime
from pathlib import Path
import unicodedata


def _words(text):
    normalized = "".join(
        " " if unicodedata.category(char).startswith("P") else char
        for char in str(text or "").lower()
    )
    return normalized.split()


def wer(reference, hypothesis):
    ref, hyp = _words(reference), _words(hypothesis)
    if not ref:
        return 0.0 if not hyp else 1.0
    previous = list(range(len(hyp) + 1))
    for row, left in enumerate(ref, 1):
        current = [row]
        for column, right in enumerate(hyp, 1):
            current.append(min(
                current[-1] + 1, previous[column] + 1,
                previous[column - 1] + (left != right),
            ))
        previous = current
    return previous[-1] / len(ref)


def _duration(turn):
    return max(0.0, float(turn.get("end", 0)) - float(turn.get("start", 0)))


def speaker_error_rate(ref_turns, hyp_turns):
    boundaries = sorted({
        float(turn[key]) for turn in [*ref_turns, *hyp_turns]
        for key in ("start", "end")
    })
    ref_names = sorted({str(turn.get("speaker", "Unknown")) for turn in ref_turns})
    hyp_names = sorted({str(turn.get("speaker", "Unknown")) for turn in hyp_turns})
    if not boundaries:
        return 0.0
    matrix = {name: {hyp: 0.0 for hyp in hyp_names} for name in ref_names}
    total = 0.0
    for start, end in zip(boundaries, boundaries[1:]):
        if end <= start:
            continue
        point = (start + end) / 2
        ref = next((str(t.get("speaker", "Unknown")) for t in ref_turns
                    if float(t["start"]) <= point < float(t["end"])), None)
        hyp = next((str(t.get("speaker", "Unknown")) for t in hyp_turns
                    if float(t["start"]) <= point < float(t["end"])), None)
        if ref is not None:
            total += end - start
            if hyp is not None:
                matrix[ref][hyp] += end - start
    if total == 0:
        return 0.0
    # Assign distinct predicted labels to reference identities for label invariance.
    best = 0.0
    for selected in itertools.permutations(hyp_names, min(len(ref_names), len(hyp_names))):
        matched = sum(matrix[name][guess] for name, guess in zip(ref_names, selected))
        best = max(best, matched)
    return max(0.0, min(1.0, (total - best) / total))


def _pr_counts(reference, hypothesis):
    ref = [bool(value.get("is_media", value.get("media", value)))
           if isinstance(value, dict) else bool(value) for value in reference]
    hyp = [bool(value.get("is_media", value.get("media", value)))
           if isinstance(value, dict) else bool(value) for value in hypothesis]
    count = max(len(ref), len(hyp))
    ref.extend([False] * (count - len(ref)))
    hyp.extend([False] * (count - len(hyp)))
    tp = sum(left and right for left, right in zip(ref, hyp))
    return tp, sum(not left and right for left, right in zip(ref, hyp)), sum(left and not right for left, right in zip(ref, hyp))


def _pr(tp, fp, fn):
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"precision": precision, "recall": recall, "f1": f1}


def media_precision_recall(ref_labels, hyp_labels):
    return _pr(*_pr_counts(ref_labels, hyp_labels))


def cigarette_metrics(ref_count, hyp_count):
    ref_count, hyp_count = max(0, int(ref_count)), max(0, int(hyp_count))
    tp = min(ref_count, hyp_count)
    return {
        "count_error": abs(ref_count - hyp_count),
        **_pr(tp, hyp_count - tp, ref_count - tp),
    }


def _event_time(event):
    for key in ("time", "start", "ts", "start_iso"):
        if event.get(key) is not None:
            try:
                return float(event[key])
            except (TypeError, ValueError):
                try:
                    return datetime.fromisoformat(str(event[key])).timestamp()
                except ValueError:
                    continue
    return None


def _event_match(reference, hypothesis, tolerance):
    unmatched = list(range(len(hypothesis)))
    tp = 0
    for event in sorted(reference, key=lambda item: (_event_time(item) is None, _event_time(item) or 0)):
        stamp = _event_time(event)
        if stamp is None:
            continue
        candidates = [
            (abs(stamp - _event_time(hypothesis[index])), index)
            for index in unmatched if _event_time(hypothesis[index]) is not None
            and abs(stamp - _event_time(hypothesis[index])) <= tolerance
        ]
        if candidates:
            _, matched = min(candidates)
            unmatched.remove(matched)
            tp += 1
    return tp, len(hypothesis) - tp, len(reference) - tp


def evaluate_golden_set(records):
    wer_edits, wer_words, speaker_errors, speaker_seconds = 0.0, 0, 0.0, 0.0
    media_counts = (0, 0, 0)
    ref_cigarettes, hyp_cigarettes = [], []
    for record in records:
        reference = record.get("reference", record.get("gold", {}))
        hypothesis = record.get("prediction", record.get("hypothesis", {}))
        ref_text = reference.get("text", "")
        ref_word_count = len(_words(ref_text))
        wer_edits += wer(ref_text, hypothesis.get("text", "")) * ref_word_count
        wer_words += ref_word_count
        ref_turns = reference.get("turns", [])
        ref_duration = sum(_duration(turn) for turn in ref_turns)
        speaker_errors += speaker_error_rate(ref_turns, hypothesis.get("turns", [])) * ref_duration
        speaker_seconds += ref_duration
        counts = _pr_counts(reference.get("media", []), hypothesis.get("media", []))
        media_counts = tuple(left + right for left, right in zip(media_counts, counts))
        ref_events = reference.get("cigarette_events", [])
        hyp_events = hypothesis.get("cigarette_events", [])
        if ref_events or hyp_events:
            tp, fp, fn = _event_match(ref_events, hyp_events,
                                      float(record.get("event_tolerance_seconds", 120)))
            ref_cigarettes.append((tp, fp, fn))
        else:
            ref_count = reference.get("cigarette_count", 0)
            hyp_count = hypothesis.get("cigarette_count", 0)
            tp = min(int(ref_count), int(hyp_count))
            ref_cigarettes.append((tp, int(hyp_count) - tp, int(ref_count) - tp))
    media = _pr(*media_counts)
    cigarette_totals = tuple(sum(item[index] for item in ref_cigarettes) for index in range(3))
    count_error = 0
    for record in records:
        reference = record.get("reference", record.get("gold", {}))
        hypothesis = record.get("prediction", record.get("hypothesis", {}))
        ref_count = len(reference["cigarette_events"]) if "cigarette_events" in reference else int(reference.get("cigarette_count", 0))
        hyp_count = len(hypothesis["cigarette_events"]) if "cigarette_events" in hypothesis else int(hypothesis.get("cigarette_count", 0))
        count_error += abs(ref_count - hyp_count)
    return {
        "wer": wer_edits / wer_words if wer_words else 0.0,
        "speaker_error": speaker_errors / speaker_seconds if speaker_seconds else 0.0,
        "media": media,
        "cigarettes": {"count_error": count_error, **_pr(*cigarette_totals)},
        "records": len(records),
    }


def _load_jsonl(path):
    with Path(path).open(encoding="utf-8") as source:
        return [json.loads(line) for line in source if line.strip()]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("golden")
    parser.add_argument("predictions")
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    gold, predicted = _load_jsonl(args.golden), _load_jsonl(args.predictions)
    if len(gold) != len(predicted):
        parser.error("golden and prediction JSONL files must have the same number of records")
    records = [{"reference": left, "prediction": right}
               for left, right in zip(gold, predicted)]
    result = evaluate_golden_set(records)
    encoded = json.dumps(result, indent=2, ensure_ascii=False)
    if args.out:
        Path(args.out).write_text(encoded + "\n", encoding="utf-8")
    print(encoded)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

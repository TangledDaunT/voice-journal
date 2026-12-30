"""Transcript-derived speaker metrics; stress and emotion are heuristic estimates."""
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta


_STRESS_CUES = re.compile(
    r"\b(?:stress(?:ed)?|tension|worried|panic|overwhelmed|anxious|"
    r"pareshan|tension|darr|ghabra|gussa|irritated|frustrated)\b", re.I
)
_EMOTION_CUES = {
    "positive": re.compile(r"\b(?:happy|glad|excited|great|good|khush|maza|accha)\b", re.I),
    "frustrated": re.compile(r"\b(?:angry|annoyed|irritated|frustrated|gussa|pareshan)\b", re.I),
    "sad": re.compile(r"\b(?:sad|upset|disappointed|dukhi|bura lag)\b", re.I),
}


def _seconds(value):
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "")
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        try:
            parsed = datetime.strptime(text, "%H:%M:%S" if text.count(":") == 2 else "%H:%M")
            return parsed.hour * 3600 + parsed.minute * 60 + parsed.second
        except ValueError:
            return None


def _merged_duration(intervals):
    intervals.sort()
    total = 0.0
    start = end = None
    for left, right in intervals:
        if end is None or left > end:
            if end is not None:
                total += end - start
            start, end = left, right
        else:
            end = max(end, right)
    return total + (end - start if end is not None else 0.0)


def analyze_speakers(segments, day):
    grouped = defaultdict(list)
    for segment in segments:
        speaker = segment.get("speaker") or "Unknown"
        text = segment.get("corrected_text") or segment.get("text") or ""
        start = _seconds(segment.get("recorded_start") or segment.get("start"))
        end = _seconds(segment.get("recorded_end") or segment.get("end"))
        if start is not None and end is not None and end > start:
            grouped[speaker].append((segment, text, start, end))

    reports = []
    for speaker, items in grouped.items():
        intervals = [(start, end) for _, _, start, end in items]
        words = [len(text.split()) for _, text, _, _ in items]
        stress_ratio = sum(bool(_STRESS_CUES.search(line)) for _, line, _, _ in items) / len(items)
        stress = "high" if stress_ratio >= 0.3 else "moderate" if stress_ratio >= 0.12 else "low"
        emotions = Counter()
        for _, line, _, _ in items:
            for emotion, pattern in _EMOTION_CUES.items():
                if pattern.search(line):
                    emotions[emotion] += 1
        emotion = emotions.most_common(1)[0][0] if emotions else "neutral"
        average_words = sum(words) / len(words)
        style = "brief" if average_words <= 7 else "detailed" if average_words >= 18 else "conversational"
        reports.append({
            "date": day,
            "speaker": speaker,
            "speaking_time_seconds": round(_merged_duration(intervals), 2),
            "stress_level": stress,
            "emotion": emotion,
            "speaking_style": style,
            "segment_count": len(items),
        })
    return reports


def weekly_report(connection, end_date):
    end = date.fromisoformat(end_date)
    start = (end - timedelta(days=6)).isoformat()
    rows = connection.execute(
        "SELECT * FROM speaker_daily WHERE date BETWEEN ? AND ? ORDER BY date, speaker",
        (start, end.isoformat()),
    ).fetchall()
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["speaker"]].append(dict(row))
    result = []
    for speaker, days in sorted(grouped.items()):
        stress = Counter(day["stress_level"] for day in days)
        emotions = Counter(day["emotion"] for day in days)
        styles = Counter(day["speaking_style"] for day in days)
        active_days = len(days)
        result.append({
            "speaker": speaker,
            "speaking_time_seconds": round(sum(day["speaking_time_seconds"] for day in days), 2),
            "stress_level": stress.most_common(1)[0][0],
            "stress_days": dict(stress),
            "emotion": emotions.most_common(1)[0][0],
            "emotion_days": dict(emotions),
            "speaking_style": styles.most_common(1)[0][0],
            "style_days": dict(styles),
            "active_days": active_days,
            "regular_or_guest": "regular" if active_days >= 3 else "guest",
        })
    return {"start_date": start, "end_date": end.isoformat(), "speakers": result}

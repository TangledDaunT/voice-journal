"""Cigarette detector merged-plateau regression tests (2026-12-31)."""
from pipeline.esp32_events import _detect_cigarettes


def _rows(points, step=10):
    rows = []
    ts = 0
    for filtered, delta, seconds in points:
        for _ in range(seconds // step):
            rows.append({
                "ts": ts, "mq": filtered, "mq_filtered": filtered,
                "mq_delta": delta, "ch0": 0, "motion": 0,
            })
            ts += step
    return rows


def test_plateau_second_cigarette_counted_once():
    # Baseline, cigarette 1 (delta 200 plateau), partial clear to a
    # trough, cigarette 2 fresh rise, long uncleared plateau, clear.
    rows = _rows([
        (2900, 0, 300),      # baseline
        (3100, 200, 1200),   # cigarette 1, plateau (cap + refractory)
        (3050, 150, 600),    # trough, still above bypass delta
        (3180, 280, 1200),   # cigarette 2 fresh rise, plateau
        (3120, 220, 1800),   # uncleared plateau, no fresh rise
        (2900, 0, 600),      # clear
    ])
    events, _ = _detect_cigarettes(rows)
    assert len(events) == 2


def test_single_plateau_not_recounted():
    rows = _rows([
        (2900, 0, 300),
        (3150, 250, 3600),   # one cigarette, room never clears for 1h
        (2900, 0, 600),
    ])
    events, _ = _detect_cigarettes(rows)
    assert len(events) == 1


def test_high_delta_bypass_confirms_without_filtered_rise():
    # Candidate starts already at plateau level: filtered rise ~0 but
    # delta sustained above 120 in a fresh episode confirms.
    rows = _rows([
        (3100, 0, 300),
        (3100, 200, 600),
        (2900, 0, 600),
    ])
    events, _ = _detect_cigarettes(rows)
    assert len(events) == 1
    assert events[0]["confirmation_rule"] == "delta_above_120_for_90s_bypass"

#!/usr/bin/env python3
"""
Unit tests for precipitation_probability.py
"""

import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / 'src'))

from precipitation_probability import calc_bracket_probs, last_day_of_month


# ── calc_bracket_probs tests ────────────────────────────────────────────────

def _make_brackets(specs):
    """Helper: create bracket list from [(low, high, market_price), ...]"""
    return [
        {'low': low, 'high': high, 'market_price': mp, 'outcome_text': f'{low}-{high}',
         'token_id': None}
        for low, high, mp in specs
    ]


def test_bracket_probs_basic():
    """All members predict ~70mm — bracket 60-80 should have ~100% prob."""
    remaining = [70.0] * 89
    actual_mm = 0.0
    brackets = _make_brackets([(60, 80, 0.5)])
    results = calc_bracket_probs(actual_mm, remaining, brackets)
    assert len(results) == 1
    assert results[0]['model_prob'] == pytest.approx(1.0)
    assert results[0]['edge'] == pytest.approx(0.5, abs=0.001)


def test_bracket_probs_zero_members_in_bracket():
    """Bracket outside all member predictions → prob=0."""
    remaining = [10.0] * 50
    actual_mm = 5.0
    brackets = _make_brackets([(100, 200, 0.3)])
    results = calc_bracket_probs(actual_mm, remaining, brackets)
    assert results[0]['model_prob'] == 0.0
    assert results[0]['edge'] == pytest.approx(-0.3, abs=0.001)


def test_bracket_probs_split_members():
    """50% members predict high, 50% low."""
    remaining = [30.0] * 50 + [80.0] * 50
    actual_mm = 0.0
    brackets = _make_brackets([
        (0, 50, 0.3),    # 50 members → 50% prob
        (50, 200, 0.6),  # 50 members → 50% prob
    ])
    results = calc_bracket_probs(actual_mm, remaining, brackets)
    assert results[0]['model_prob'] == pytest.approx(0.5, abs=0.01)
    assert results[1]['model_prob'] == pytest.approx(0.5, abs=0.01)


def test_bracket_probs_with_actual_accumulated():
    """Actual accumulated mm shifts all members into upper bracket."""
    remaining = [20.0] * 89     # each member predicts 20mm more
    actual_mm = 85.0             # already accumulated
    # Total per member: 85 + 20 = 105mm
    brackets = _make_brackets([
        (0, 100, 0.5),    # total 105 → not in this bracket
        (100, 150, 0.4),  # total 105 → all in this bracket
    ])
    results = calc_bracket_probs(actual_mm, remaining, brackets)
    assert results[0]['model_prob'] == pytest.approx(0.0, abs=0.01)
    assert results[1]['model_prob'] == pytest.approx(1.0, abs=0.01)


def test_bracket_probs_open_ended_upper():
    """Bracket with high=inf captures all above the threshold."""
    remaining = [60.0, 80.0, 100.0, 120.0]  # 4 members
    actual_mm = 0.0
    brackets = _make_brackets([(90, math.inf, 0.2)])
    results = calc_bracket_probs(actual_mm, remaining, brackets)
    # members 100 and 120 are ≥ 90mm → 50%
    assert results[0]['model_prob'] == pytest.approx(0.5, abs=0.01)


def test_bracket_probs_kelly_positive():
    """Kelly should be positive when edge > 0."""
    remaining = [50.0] * 89
    actual_mm = 0.0
    brackets = _make_brackets([(40, 60, 0.3)])   # model=100%, market=30% → edge=70%
    results = calc_bracket_probs(actual_mm, remaining, brackets)
    assert results[0]['kelly'] > 0


def test_bracket_probs_empty_members():
    """No ensemble members → brackets returned unchanged (no model_prob)."""
    brackets = _make_brackets([(0, 50, 0.5)])
    results = calc_bracket_probs(0.0, [], brackets)
    # Should return brackets without crashing
    assert len(results) == 1


# ── last_day_of_month tests ─────────────────────────────────────────────────

def test_last_day_march():
    from datetime import date
    assert last_day_of_month(2026, 3) == date(2026, 3, 31)


def test_last_day_february_non_leap():
    from datetime import date
    assert last_day_of_month(2026, 2) == date(2026, 2, 28)


def test_last_day_february_leap():
    from datetime import date
    assert last_day_of_month(2024, 2) == date(2024, 2, 29)


def test_last_day_december():
    from datetime import date
    assert last_day_of_month(2026, 12) == date(2026, 12, 31)


if __name__ == '__main__':
    pytest.main([__file__, '-v'])

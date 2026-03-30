#!/usr/bin/env python3
"""
Unit tests for precipitation_markets.py
"""

import math
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / 'src'))

from precipitation_markets import (
    parse_bracket,
    parse_precipitation_question,
    is_in_entry_window,
)


# ── parse_bracket tests ──────────────────────────────────────────────────────

def test_parse_range_mm():
    r = parse_bracket('20-30mm')
    assert r['low'] == 20.0
    assert r['high'] == 30.0
    assert r['converted_from_inches'] is False


def test_parse_range_mm_spaces():
    r = parse_bracket('30 - 40 mm')
    assert r['low'] == 30.0
    assert r['high'] == 40.0


def test_parse_less_than_mm():
    r = parse_bracket('< 10mm')
    assert r['low'] == 0.0
    assert r['high'] == 10.0


def test_parse_open_ended_mm():
    r = parse_bracket('75mm+')
    assert r['low'] == 75.0
    assert math.isinf(r['high'])


def test_parse_range_inches():
    r = parse_bracket('3-4 inches')
    assert r['low'] == pytest.approx(3 * 25.4, abs=0.1)
    assert r['high'] == pytest.approx(4 * 25.4, abs=0.1)
    assert r['converted_from_inches'] is True


def test_parse_less_than_inches():
    r = parse_bracket('<2 inches')
    assert r['low'] == 0.0
    assert r['high'] == pytest.approx(2 * 25.4, abs=0.1)


def test_parse_open_ended_inches():
    r = parse_bracket('2+ inches')
    assert r['low'] == pytest.approx(2 * 25.4, abs=0.1)
    assert math.isinf(r['high'])


def test_parse_large_range():
    r = parse_bracket('140-150mm')
    assert r['low'] == 140.0
    assert r['high'] == 150.0


def test_parse_unknown_returns_none():
    r = parse_bracket('something weird')
    assert r is None


def test_parse_en_dash():
    r = parse_bracket('20–30mm')   # en-dash
    assert r['low'] == 20.0
    assert r['high'] == 30.0


# ── parse_precipitation_question tests ──────────────────────────────────────

def test_question_london_march():
    r = parse_precipitation_question('Precipitation in London in March?')
    assert r['city'] == 'London'
    assert r['month'] == 3


def test_question_seattle_april():
    r = parse_precipitation_question('Precipitation in Seattle in April?')
    assert r['city'] == 'Seattle'
    assert r['month'] == 4


def test_question_nyc_alias():
    r = parse_precipitation_question('Precipitation in New York in March?')
    assert r['city'] == 'NYC'


def test_question_no_month_returns_none():
    r = parse_precipitation_question('Precipitation in London?')
    assert r is None


def test_question_no_city_returns_none():
    r = parse_precipitation_question('Precipitation in Tokyo in March?')
    assert r is None


def test_question_case_insensitive():
    r = parse_precipitation_question('precipitation in LONDON in march?')
    assert r['city'] == 'London'
    assert r['month'] == 3


# ── is_in_entry_window tests ─────────────────────────────────────────────────

def test_window_day_20_valid():
    ok, reason = is_in_entry_window(date(2026, 3, 20), month=3, year=2026)
    assert ok is True
    assert reason == 'ok'


def test_window_day_14_too_early():
    ok, reason = is_in_entry_window(date(2026, 3, 14), month=3, year=2026)
    assert ok is False
    assert 'too_early' in reason


def test_window_day_26_too_late():
    ok, reason = is_in_entry_window(date(2026, 3, 26), month=3, year=2026)
    assert ok is False
    assert 'too_late' in reason


def test_window_wrong_month():
    ok, reason = is_in_entry_window(date(2026, 4, 20), month=3, year=2026)
    assert ok is False
    assert 'wrong_month' in reason


def test_window_boundary_day_15():
    ok, _ = is_in_entry_window(date(2026, 3, 15), month=3, year=2026)
    assert ok is True


def test_window_boundary_day_25():
    ok, _ = is_in_entry_window(date(2026, 3, 25), month=3, year=2026)
    assert ok is True


if __name__ == '__main__':
    pytest.main([__file__, '-v'])

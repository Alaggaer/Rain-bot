#!/usr/bin/env python3
"""
Unit tests for oracle_resolver.py
"""

import json
import math
import sys
import tempfile
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / 'src'))

from oracle_resolver import (
    _bracket_won,
    _resolution_available,
    resolve_trades,
    calibration_summary,
)


# ── _bracket_won ─────────────────────────────────────────────────────────────

def test_bracket_won_inside():
    assert _bracket_won(45.0, 40.0, 50.0) is True

def test_bracket_won_on_low_boundary():
    assert _bracket_won(40.0, 40.0, 50.0) is True   # inclusive

def test_bracket_won_on_high_boundary():
    assert _bracket_won(50.0, 40.0, 50.0) is False   # exclusive

def test_bracket_won_below():
    assert _bracket_won(35.0, 40.0, 50.0) is False

def test_bracket_won_above():
    assert _bracket_won(60.0, 40.0, 50.0) is False

def test_bracket_won_open_ended():
    assert _bracket_won(200.0, 75.0, math.inf) is True
    assert _bracket_won(74.9, 75.0, math.inf) is False

def test_bracket_won_zero_low():
    assert _bracket_won(5.0, 0.0, 10.0) is True
    assert _bracket_won(0.0, 0.0, 10.0) is True


# ── _resolution_available ─────────────────────────────────────────────────────

def test_resolution_not_available_same_month():
    ok, reason = _resolution_available(2026, 3, date(2026, 3, 20))
    assert ok is False
    assert 'not finished' in reason

def test_resolution_available_next_month():
    ok, reason = _resolution_available(2026, 3, date(2026, 4, 5))
    assert ok is True

def test_resolution_past_retry_window():
    ok, reason = _resolution_available(2026, 3, date(2026, 4, 20))
    assert ok is False
    assert 'retry window' in reason

def test_resolution_december_boundary():
    # December resolved in January
    ok, _ = _resolution_available(2026, 12, date(2027, 1, 3))
    assert ok is True


# ── resolve_trades (integration with temp files) ─────────────────────────────

def _make_open_trade(city, year, month, low, high, market_price_pct=30.0, size=2.0):
    return {
        'id': f'test_{city}_{year}{month:02d}',
        'status': 'open',
        'city': city,
        'year': year,
        'month': month,
        'outcome_text': f'{low}-{high}mm',
        'low_mm': low,
        'high_mm': high,
        'market_price_pct': market_price_pct,
        'position_size_usdc': size,
        'opened_date': f'{year}-{month:02d}-20',
    }

def _make_open_shadow(city, year, month, low, high, market_price_pct=30.0):
    return {
        'id': f'shadow_{city}_{year}{month:02d}',
        'status': 'open',
        'city': city,
        'year': year,
        'month': month,
        'outcome_text': f'{low}-{high}mm',
        'low_mm': low,
        'high_mm': high,
        'market_price_pct': market_price_pct,
        'policy': 'entry_window_closed',
    }


@pytest.fixture
def temp_logs(tmp_path, monkeypatch):
    """Redirect get_logs_dir() to a temp directory in all modules that use it."""
    import oracle_resolver
    import trade_tracker
    monkeypatch.setattr(oracle_resolver, 'get_logs_dir', lambda: tmp_path)
    monkeypatch.setattr(trade_tracker, 'get_logs_dir', lambda: tmp_path)
    return tmp_path


def test_resolve_trade_won(temp_logs):
    trade = _make_open_trade('London', 2026, 3, 40.0, 50.0, market_price_pct=30.0, size=2.0)
    (temp_logs / 'trades.json').write_text(json.dumps([trade]))
    (temp_logs / 'shadow_trades.json').write_text(json.dumps([]))

    city_config = {'name': 'London', 'unit': 'mm', 'source': 'metoffice_heathrow'}
    # Mock: actual = 44.5mm → inside [40, 50)
    with patch('oracle_resolver.fetch_official_accumulation', return_value=44.5):
        result = resolve_trades([city_config], today=date(2026, 4, 5))

    assert result['resolved_trades'] == 1
    resolved = json.loads((temp_logs / 'trades.json').read_text())
    assert resolved[0]['status'] == 'won'
    assert resolved[0]['outcome_mm'] == 44.5
    # P&L: 2 USDC at 30% → 2/0.3 = 6.67 shares → 6.67 - 2 = 4.67
    assert resolved[0]['pnl_usdc'] == pytest.approx(4.67, abs=0.01)


def test_resolve_trade_lost(temp_logs):
    trade = _make_open_trade('London', 2026, 3, 40.0, 50.0, market_price_pct=30.0, size=2.0)
    (temp_logs / 'trades.json').write_text(json.dumps([trade]))
    (temp_logs / 'shadow_trades.json').write_text(json.dumps([]))

    city_config = {'name': 'London', 'unit': 'mm', 'source': 'metoffice_heathrow'}
    # Mock: actual = 62.0mm → outside [40, 50)
    with patch('oracle_resolver.fetch_official_accumulation', return_value=62.0):
        result = resolve_trades([city_config], today=date(2026, 4, 5))

    assert result['resolved_trades'] == 1
    resolved = json.loads((temp_logs / 'trades.json').read_text())
    assert resolved[0]['status'] == 'lost'
    assert resolved[0]['pnl_usdc'] == -2.0


def test_resolve_shadow_won(temp_logs):
    shadow = _make_open_shadow('Seattle', 2026, 3, 3.0 * 25.4, 4.0 * 25.4, market_price_pct=25.0)
    (temp_logs / 'trades.json').write_text(json.dumps([]))
    (temp_logs / 'shadow_trades.json').write_text(json.dumps([shadow]))

    city_config = {'name': 'Seattle', 'unit': 'inches', 'noaa_station': 'USW00024233'}
    # actual = 85mm = 3.35 inches → inside [76.2, 101.6)
    with patch('oracle_resolver.fetch_official_accumulation', return_value=85.0):
        result = resolve_trades([city_config], today=date(2026, 4, 5))

    assert result['resolved_shadows'] == 1
    resolved = json.loads((temp_logs / 'shadow_trades.json').read_text())
    assert resolved[0]['status'] == 'won'
    # Shadow P&L: 1/0.25 - 1 = 3.0
    assert resolved[0]['shadow_pnl_usdc'] == pytest.approx(3.0, abs=0.01)


def test_resolve_skips_when_data_unavailable(temp_logs):
    trade = _make_open_trade('London', 2026, 3, 40.0, 50.0)
    (temp_logs / 'trades.json').write_text(json.dumps([trade]))
    (temp_logs / 'shadow_trades.json').write_text(json.dumps([]))

    city_config = {'name': 'London', 'unit': 'mm', 'source': 'metoffice_heathrow'}
    # Data not yet available → None
    with patch('oracle_resolver.fetch_official_accumulation', return_value=None):
        result = resolve_trades([city_config], today=date(2026, 4, 5))

    assert result['resolved_trades'] == 0
    assert result['skipped'] == 1
    # Trade remains open
    resolved = json.loads((temp_logs / 'trades.json').read_text())
    assert resolved[0]['status'] == 'open'


def test_resolve_skips_month_not_finished(temp_logs):
    trade = _make_open_trade('London', 2026, 3, 40.0, 50.0)
    (temp_logs / 'trades.json').write_text(json.dumps([trade]))
    (temp_logs / 'shadow_trades.json').write_text(json.dumps([]))

    city_config = {'name': 'London', 'unit': 'mm', 'source': 'metoffice_heathrow'}
    # today is still in March → resolution not available
    with patch('oracle_resolver.fetch_official_accumulation', return_value=44.5):
        result = resolve_trades([city_config], today=date(2026, 3, 25))

    assert result['resolved_trades'] == 0


def test_resolve_already_resolved_not_touched(temp_logs):
    trade = _make_open_trade('London', 2026, 3, 40.0, 50.0)
    trade['status'] = 'won'   # already resolved
    trade['pnl_usdc'] = 3.5
    (temp_logs / 'trades.json').write_text(json.dumps([trade]))
    (temp_logs / 'shadow_trades.json').write_text(json.dumps([]))

    city_config = {'name': 'London', 'unit': 'mm', 'source': 'metoffice_heathrow'}
    with patch('oracle_resolver.fetch_official_accumulation', return_value=44.5):
        result = resolve_trades([city_config], today=date(2026, 4, 5))

    assert result['resolved_trades'] == 0   # already resolved, not touched


# ── calibration_summary ───────────────────────────────────────────────────────

def test_calibration_summary_empty(temp_logs):
    (temp_logs / 'shadow_trades.json').write_text(json.dumps([]))
    result = calibration_summary()
    assert result.get('resolved') == 0
    assert 'no data' in result.get('message', '')


def test_calibration_summary_with_data(temp_logs):
    shadows = [
        {**_make_open_shadow('London', 2026, 3, 40, 50, 30), 'status': 'won',
         'shadow_pnl_usdc': 2.33, 'edge_pct': 12.0},
        {**_make_open_shadow('London', 2026, 3, 50, 60, 20), 'status': 'lost',
         'shadow_pnl_usdc': -1.0, 'edge_pct': 8.0},
        {**_make_open_shadow('London', 2026, 3, 30, 40, 15), 'status': 'won',
         'shadow_pnl_usdc': 5.67, 'edge_pct': 15.0},
    ]
    (temp_logs / 'shadow_trades.json').write_text(json.dumps(shadows))

    result = calibration_summary('London')
    london = result['London']
    assert london['resolved'] == 3
    assert london['won'] == 2
    assert london['winrate'] == pytest.approx(2/3, abs=0.01)
    assert london['avg_edge_pct'] == pytest.approx((12+8+15)/3, abs=0.01)


if __name__ == '__main__':
    pytest.main([__file__, '-v'])

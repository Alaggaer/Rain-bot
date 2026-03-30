#!/usr/bin/env python3
"""
Unit tests for precipitation_sources.py

Tests the parsing logic without hitting live APIs (mocked HTTP responses).
"""

import gzip
import io
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / 'src'))

from precipitation_sources import (
    fetch_noaa_ghcnd_accumulation,
    _parse_heathrowdata_txt,
    fetch_official_accumulation,
    NOAA_STATIONS,
)


# ── NOAA GHCND tests ────────────────────────────────────────────────────────

def _make_noaa_csv_gz(rows: list[str]) -> bytes:
    """Create a gzipped CSV-like content for testing."""
    content = '\n'.join(rows).encode('utf-8')
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode='wb') as gz:
        gz.write(content)
    return buf.getvalue()


def test_noaa_parse_simple():
    """Test basic PRCP accumulation parsing."""
    rows = [
        'USW00024233,20260315,PRCP,50,,,S,',    # 5.0 mm
        'USW00024233,20260316,PRCP,120,,,S,',   # 12.0 mm
        'USW00024233,20260317,PRCP,0,,,S,',     # 0.0 mm
        'USW00024233,20260315,TMAX,200,,,S,',   # not PRCP, skip
    ]
    gz_content = _make_noaa_csv_gz(rows)

    mock_resp = MagicMock()
    mock_resp.content = gz_content
    mock_resp.raise_for_status = MagicMock()

    with patch('precipitation_sources.requests.get', return_value=mock_resp):
        result = fetch_noaa_ghcnd_accumulation('USW00024233', 2026, 3, unit='mm')

    assert result == 17.0, f"Expected 17.0, got {result}"


def test_noaa_parse_quality_flag_skip():
    """Erroneous values (qflag=X) must be skipped."""
    # NOAA GHCND columns: STATION,DATE,ELEMENT,VALUE,MFLAG,QFLAG,SFLAG,OBS_TIME
    # QFLAG is at index 5 (parts[5])
    rows = [
        'USW00024233,20260315,PRCP,500,,X,S,',   # QFLAG=X → erroneous, skip
        'USW00024233,20260316,PRCP,100,,,S,',    # QFLAG=empty → 10.0 mm
    ]
    gz_content = _make_noaa_csv_gz(rows)
    mock_resp = MagicMock()
    mock_resp.content = gz_content
    mock_resp.raise_for_status = MagicMock()

    with patch('precipitation_sources.requests.get', return_value=mock_resp):
        result = fetch_noaa_ghcnd_accumulation('USW00024233', 2026, 3, unit='mm')

    assert result == 10.0, f"Expected 10.0, got {result}"


def test_noaa_parse_missing_value():
    """Missing values (-9999) must be skipped."""
    rows = [
        'USW00024233,20260315,PRCP,-9999,,,S,',  # missing, skip
        'USW00024233,20260316,PRCP,50,,,S,',     # 5.0 mm
    ]
    gz_content = _make_noaa_csv_gz(rows)
    mock_resp = MagicMock()
    mock_resp.content = gz_content
    mock_resp.raise_for_status = MagicMock()

    with patch('precipitation_sources.requests.get', return_value=mock_resp):
        result = fetch_noaa_ghcnd_accumulation('USW00024233', 2026, 3, unit='mm')

    assert result == 5.0


def test_noaa_parse_inches():
    """Unit conversion: mm → inches."""
    rows = ['USW00024233,20260315,PRCP,254,,,S,']   # 25.4mm = 1.0 inch
    gz_content = _make_noaa_csv_gz(rows)
    mock_resp = MagicMock()
    mock_resp.content = gz_content
    mock_resp.raise_for_status = MagicMock()

    with patch('precipitation_sources.requests.get', return_value=mock_resp):
        result = fetch_noaa_ghcnd_accumulation('USW00024233', 2026, 3, unit='inches')

    assert result == pytest.approx(1.0, abs=0.01)


def test_noaa_no_data_returns_none():
    """No PRCP records for the target month → None."""
    rows = ['USW00024233,20260215,PRCP,100,,,S,']   # different month
    gz_content = _make_noaa_csv_gz(rows)
    mock_resp = MagicMock()
    mock_resp.content = gz_content
    mock_resp.raise_for_status = MagicMock()

    with patch('precipitation_sources.requests.get', return_value=mock_resp):
        result = fetch_noaa_ghcnd_accumulation('USW00024233', 2026, 3, unit='mm')

    assert result is None


def test_noaa_network_error_returns_none():
    """Network error → None (no exception raised to caller)."""
    import requests as req
    with patch('precipitation_sources.requests.get', side_effect=req.RequestException("timeout")):
        result = fetch_noaa_ghcnd_accumulation('USW00024233', 2026, 3)
    assert result is None


# ── Met Office heathrowdata.txt tests ────────────────────────────────────────

HEATHROW_SAMPLE = """Heathrow
Station data
    yyyy  mm   tmax    tmin      af    rain     sun
              degC    degC    days      mm   hours
2026   1   9.5    3.2    2   62.3   45.1
2026   2   10.1   4.0    0   38.5   80.2   Provisional
2026   3   11.2   5.1    0   45.7  ---     Provisional
"""


def test_metoffice_parse_completed_month():
    mock_resp = MagicMock()
    mock_resp.text = HEATHROW_SAMPLE
    mock_resp.raise_for_status = MagicMock()

    with patch('precipitation_sources.requests.get', return_value=mock_resp):
        result = _parse_heathrowdata_txt(2026, 1)

    assert result == 62.3


def test_metoffice_parse_provisional():
    mock_resp = MagicMock()
    mock_resp.text = HEATHROW_SAMPLE
    mock_resp.raise_for_status = MagicMock()

    with patch('precipitation_sources.requests.get', return_value=mock_resp):
        result = _parse_heathrowdata_txt(2026, 2)

    assert result == 38.5


def test_metoffice_parse_month_not_found():
    mock_resp = MagicMock()
    mock_resp.text = HEATHROW_SAMPLE
    mock_resp.raise_for_status = MagicMock()

    with patch('precipitation_sources.requests.get', return_value=mock_resp):
        result = _parse_heathrowdata_txt(2026, 6)   # not in sample

    assert result is None


# ── Dispatcher tests ─────────────────────────────────────────────────────────

def test_dispatcher_noaa_seattle():
    """Dispatcher routes Seattle → NOAA GHCND."""
    city_config = {
        'name': 'Seattle',
        'unit': 'inches',
        'noaa_station': 'USW00024233',
    }
    rows = ['USW00024233,20260320,PRCP,508,,,S,']   # 50.8mm = 2.0 inches
    gz_content = _make_noaa_csv_gz(rows)
    mock_resp = MagicMock()
    mock_resp.content = gz_content
    mock_resp.raise_for_status = MagicMock()

    with patch('precipitation_sources.requests.get', return_value=mock_resp):
        result = fetch_official_accumulation(city_config, 2026, 3)

    assert result == pytest.approx(2.0, abs=0.01)


def test_dispatcher_unknown_city():
    """Unknown source config → None."""
    city_config = {'name': 'Tokyo', 'unit': 'mm'}
    result = fetch_official_accumulation(city_config, 2026, 3)
    assert result is None


if __name__ == '__main__':
    pytest.main([__file__, '-v'])

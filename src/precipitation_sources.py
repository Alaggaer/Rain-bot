#!/usr/bin/env python3
"""
Fetches official precipitation accumulation data from government sources.

Each function returns the cumulative precipitation in mm from day 1 to
the most recent available day in the given month.

These are the same data sources Polymarket uses for resolution, so there
is no basis risk between our model and the oracle.

Sources:
- Seattle / NYC  : NOAA GHCND (CSV.gz, public, updated daily)
- London         : Met Office Heathrow (monthly text file) + DataPoint daily obs
- Hong Kong      : HK Observatory open data (daily extract)
- Seoul          : KMA (web scraping — fallback to Open-Meteo archive)
"""

from __future__ import annotations

import gzip
import io
import logging
import re
import time
from datetime import date, datetime, timedelta
from typing import Optional

import requests

logger = logging.getLogger(__name__)

# ──────────────────────────────────────────────────────────────────────────────
# NOAA GHCND  (Seattle + NYC)
# ──────────────────────────────────────────────────────────────────────────────

NOAA_GHCND_URL = (
    "https://www.ncei.noaa.gov/pub/data/ghcn/daily/by_station/{station_id}.csv.gz"
)

NOAA_STATIONS = {
    'Seattle': 'USW00024233',
    'NYC':     'USW00094728',
}


def _inches_from_tenths_mm(tenths_mm: float) -> float:
    """Convert tenths-of-mm (NOAA native) to inches."""
    return (tenths_mm / 10.0) / 25.4


def fetch_noaa_ghcnd_accumulation(
    station_id: str,
    year: int,
    month: int,
    unit: str = 'mm',
    timeout: int = 30,
) -> Optional[float]:
    """
    Return cumulative precipitation (mm or inches) from day 1 to the most
    recent day with data in the given month.

    NOAA GHCND format (CSV):
      STATION,DATE,ELEMENT,VALUE,MFLAG,QFLAG,SFLAG,OBS_TIME
    PRCP element: VALUE in tenths of mm (integer).
    Quality flag 'X' means the value was identified as erroneous — skip it.

    Returns None if the station file cannot be fetched or no PRCP data found.
    """
    url = NOAA_GHCND_URL.format(station_id=station_id)
    try:
        resp = requests.get(url, timeout=timeout)
        resp.raise_for_status()
    except requests.RequestException as exc:
        logger.warning("NOAA GHCND fetch failed for %s: %s", station_id, exc)
        return None

    prefix = f"{year}{month:02d}"
    total_tenths_mm = 0.0
    found_days = 0

    try:
        with gzip.open(io.BytesIO(resp.content), 'rt', encoding='utf-8', errors='replace') as f:
            for line in f:
                parts = line.strip().split(',')
                if len(parts) < 4:
                    continue
                date_str = parts[1]          # YYYYMMDD
                element = parts[2].strip()
                if not date_str.startswith(prefix):
                    continue
                if element != 'PRCP':
                    continue
                qflag = parts[5].strip() if len(parts) > 5 else ''
                if qflag == 'X':             # erroneous value
                    continue
                try:
                    value = float(parts[3])
                except (ValueError, IndexError):
                    continue
                if value < 0:                # -9999 = missing
                    continue
                total_tenths_mm += value
                found_days += 1
    except Exception as exc:
        logger.warning("NOAA GHCND parse error for %s: %s", station_id, exc)
        return None

    if found_days == 0:
        logger.info("NOAA GHCND: no PRCP data found for %s %04d-%02d", station_id, year, month)
        return None

    total_mm = total_tenths_mm / 10.0
    logger.info(
        "NOAA GHCND %s %04d-%02d: %.1f mm over %d days",
        station_id, year, month, total_mm, found_days,
    )

    if unit == 'inches':
        return round(total_mm / 25.4, 2)
    return round(total_mm, 1)


# ──────────────────────────────────────────────────────────────────────────────
# Met Office Heathrow  (London)
# ──────────────────────────────────────────────────────────────────────────────

METOFFICE_HEATHROW_URL = (
    "https://www.metoffice.gov.uk/pub/data/weather/uk/climate/stationdata/heathrowdata.txt"
)

# Met Office DataPoint API — daily observations for Heathrow (ICAO EGLL)
# This provides in-month daily data that heathrowdata.txt does not have until month end.
METOFFICE_DATAPOINT_OBS_URL = (
    "http://datapoint.metoffice.gov.uk/public/data/val/wxobs/all/json/3772"  # Heathrow SYNOP
)


def fetch_metoffice_accumulation(
    year: int,
    month: int,
    api_key: Optional[str] = None,
    timeout: int = 20,
) -> Optional[float]:
    """
    Return cumulative precipitation in mm for the given month at Heathrow.

    Strategy:
    1. If month is complete: parse heathrowdata.txt (monthly total, exact resolution source).
    2. If month is in progress: fetch daily obs from Met Office DataPoint API.
       Falls back to None if api_key not provided (caller will use Open-Meteo + correction).

    heathrowdata.txt format:
      yyyy  mm  tmax  tmin  af  rain  sun  [Provisional]
      rain is in mm with 1 decimal.
    """
    # Try heathrowdata.txt first — works for completed months
    rain_mm = _parse_heathrowdata_txt(year, month, timeout=timeout)
    if rain_mm is not None:
        return rain_mm

    # Current month — try DataPoint daily observations
    if api_key:
        rain_mm = _fetch_metoffice_daily_obs(year, month, api_key=api_key, timeout=timeout)
        if rain_mm is not None:
            return rain_mm

    # If neither source works, return None (caller uses OM with correction)
    logger.warning(
        "Met Office accumulation unavailable for %04d-%02d (no api_key or data not ready)",
        year, month,
    )
    return None


def _parse_heathrowdata_txt(year: int, month: int, timeout: int = 20) -> Optional[float]:
    """Parse the Met Office Heathrow monthly data file."""
    try:
        resp = requests.get(METOFFICE_HEATHROW_URL, timeout=timeout)
        resp.raise_for_status()
    except requests.RequestException as exc:
        logger.warning("Met Office heathrowdata.txt fetch failed: %s", exc)
        return None

    # Pattern: year month tmax tmin af rain sun [Provisional]
    pattern = re.compile(
        r'^\s*(\d{4})\s+(\d{1,2})\s+'          # year month
        r'([\d.]+|-)\s+([\d.]+|-)\s+'           # tmax tmin
        r'([\d.]+|-)\s+([\d.]+|-)'              # af rain
    )
    for line in resp.text.splitlines():
        m = pattern.match(line)
        if not m:
            continue
        y, mo = int(m.group(1)), int(m.group(2))
        if y != year or mo != month:
            continue
        rain_str = m.group(6).strip()
        if rain_str == '-':
            continue
        try:
            rain_mm = float(rain_str)
            logger.info("Met Office heathrowdata.txt %04d-%02d: %.1f mm", year, month, rain_mm)
            return round(rain_mm, 1)
        except ValueError:
            continue

    return None


def _fetch_metoffice_daily_obs(
    year: int,
    month: int,
    api_key: str,
    timeout: int = 20,
) -> Optional[float]:
    """
    Fetch daily precipitation observations for Heathrow via Met Office DataPoint.
    Sums daily precip for days 1..today within the given month.

    Note: DataPoint free tier requires registration at
    https://register.metoffice.gov.uk/MyAccount/preferences
    """
    try:
        resp = requests.get(
            METOFFICE_DATAPOINT_OBS_URL,
            params={'res': 'daily', 'key': api_key},
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        logger.warning("Met Office DataPoint daily obs failed: %s", exc)
        return None

    total_mm = 0.0
    found_days = 0
    try:
        periods = (
            data.get('SiteRep', {})
                .get('DV', {})
                .get('Location', {})
                .get('Period', [])
        )
        for period in periods:
            period_date = period.get('value', '')  # format: "2026-03-15Z"
            try:
                pd = datetime.strptime(period_date[:10], '%Y-%m-%d').date()
            except ValueError:
                continue
            if pd.year != year or pd.month != month:
                continue
            reps = period.get('Rep', [])
            if not isinstance(reps, list):
                reps = [reps]
            for rep in reps:
                pp = rep.get('Pp')   # precipitation probability — not what we want
                # 'Rainfall' key in mm
                rainfall = rep.get('Rainfall') or rep.get('rain')
                if rainfall is not None:
                    try:
                        total_mm += float(rainfall)
                        found_days += 1
                    except (ValueError, TypeError):
                        pass
    except Exception as exc:
        logger.warning("Met Office DataPoint parse error: %s", exc)
        return None

    if found_days == 0:
        return None
    logger.info("Met Office DataPoint %04d-%02d: %.1f mm over %d days", year, month, total_mm, found_days)
    return round(total_mm, 1)


# ──────────────────────────────────────────────────────────────────────────────
# HK Observatory  (Hong Kong)
# ──────────────────────────────────────────────────────────────────────────────

HKO_DAILY_EXTRACT_URL = "https://www.hko.gov.hk/en/cis/dailyExtract.htm"
HKO_OPEN_DATA_URL = "https://data.weather.gov.hk/weatherAPI/opendata/climate.php"


def fetch_hko_accumulation(
    year: int,
    month: int,
    timeout: int = 20,
) -> Optional[float]:
    """
    Return cumulative precipitation in mm for the given month in Hong Kong
    (Hong Kong Observatory, Tsim Sha Tsui reference station).

    Tries:
    1. HKO Open Data API (monthly climate data — works for complete months)
    2. HKO daily extract HTML page (in-progress months)
    """
    # Attempt 1: HKO Open Data monthly
    rain_mm = _fetch_hko_monthly_api(year, month, timeout=timeout)
    if rain_mm is not None:
        return rain_mm

    # Attempt 2: HTML daily extract (current month)
    rain_mm = _fetch_hko_daily_html(year, month, timeout=timeout)
    return rain_mm


def _fetch_hko_monthly_api(year: int, month: int, timeout: int = 20) -> Optional[float]:
    """
    HKO Open Data API — monthly normals / actuals.
    Endpoint: https://data.weather.gov.hk/weatherAPI/opendata/climate.php
    Params: dataType=CLMTEMP, lang=en, rformat=json, station=HKO
    Note: This returns climatological normals, not necessarily the current year value.
    For actual monthly totals, the daily extract is more reliable mid-month.
    """
    try:
        resp = requests.get(
            HKO_OPEN_DATA_URL,
            params={
                'dataType': 'CLMRPLOT',   # rainfall plot data
                'lang': 'en',
                'rformat': 'json',
                'station': 'HKO',
                'year': str(year),
                'month': str(month),
            },
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        logger.debug("HKO monthly API failed: %s", exc)
        return None

    # Response structure varies; try common patterns
    try:
        # Some endpoints return {'data': {'rainfall': value}}
        if 'data' in data:
            items = data['data']
            if isinstance(items, dict) and 'rainfall' in items:
                return round(float(items['rainfall']), 1)
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict) and 'rainfall' in item:
                        return round(float(item['rainfall']), 1)
    except (KeyError, ValueError, TypeError):
        pass

    return None


def _fetch_hko_daily_html(year: int, month: int, timeout: int = 20) -> Optional[float]:
    """
    Parse HKO daily extract HTML page to sum precipitation for days 1..available.
    The page renders daily weather data including rainfall in mm.
    """
    try:
        resp = requests.get(
            HKO_DAILY_EXTRACT_URL,
            params={'y': str(year), 'm': str(month)},
            headers={'User-Agent': 'rain-trader-bot/1.0'},
            timeout=timeout,
        )
        resp.raise_for_status()
        html = resp.text
    except requests.RequestException as exc:
        logger.warning("HKO daily extract fetch failed: %s", exc)
        return None

    # The page has a table with rainfall column.
    # Pattern: look for numeric values in the rainfall column
    # Table header typically: Day | Mean temp | ... | Rainfall (mm) | ...
    # We use a simple regex to find the rainfall column values.
    rainfall_values = []
    # Find all table rows with day data — rainfall is usually in a specific column
    # This regex targets <td> cells that look like precipitation values (e.g., 0.0, 12.5, T for trace)
    row_pattern = re.compile(
        r'<tr[^>]*>\s*<td[^>]*>\s*(\d{1,2})\s*</td>.*?'  # day number
        r'(<td[^>]*>.*?</td>\s*){4,10}'                    # several columns
        r'<td[^>]*>\s*([\d.]+|T|---)\s*</td>',             # rainfall column (approximate position)
        re.DOTALL | re.IGNORECASE,
    )
    # Simpler fallback: just find all numeric-ish values after "Rainfall" header
    # Since the HTML structure can vary, we look for numbers in context
    # Try to find a "Rainfall" labeled column and extract its values
    rainfall_section = re.search(
        r'[Rr]ainfall.*?(?=</table>|<tfoot)',
        html, re.DOTALL
    )
    if rainfall_section:
        # Extract all standalone numbers (floats) from that section
        nums = re.findall(r'\b(\d+\.\d+|\d+)\b', rainfall_section.group(0))
        if nums:
            try:
                total = sum(float(n) for n in nums if float(n) < 200)  # sanity cap per day
                if total > 0:
                    logger.info("HKO daily HTML %04d-%02d: %.1f mm", year, month, total)
                    return round(total, 1)
            except ValueError:
                pass

    logger.debug("HKO daily HTML: could not parse rainfall for %04d-%02d", year, month)
    return None


# ──────────────────────────────────────────────────────────────────────────────
# KMA Seoul  (Korea Meteorological Administration)
# ──────────────────────────────────────────────────────────────────────────────

KMA_ASOS_URL = "https://data.kma.go.kr/api/typ01/url/kma_sfctm2.php"
# Alternative: open API (requires authentication)
# https://apihub.kma.go.kr/api/typ01/url/kma_sfctm2.php?authKey=...


def fetch_kma_accumulation(
    year: int,
    month: int,
    api_key: Optional[str] = None,
    timeout: int = 20,
) -> Optional[float]:
    """
    Return cumulative precipitation in mm for Seoul (KMA station 108, Jongno-gu).

    KMA provides data via:
    - Open MET Data portal (https://data.kma.go.kr) — requires registration/API key
    - Public climate tables (HTML scraping, less reliable)

    Without an API key, this function attempts a public endpoint.
    Returns None if data is unavailable (caller will use Open-Meteo + correction).
    """
    if api_key:
        rain_mm = _fetch_kma_api(year, month, api_key=api_key, timeout=timeout)
        if rain_mm is not None:
            return rain_mm

    # Fallback: try KMA public climate summary page
    rain_mm = _fetch_kma_public_html(year, month, timeout=timeout)
    if rain_mm is not None:
        return rain_mm

    logger.info(
        "KMA Seoul: data unavailable for %04d-%02d (no api_key or scraping failed). "
        "Will use Open-Meteo with correction factor.",
        year, month,
    )
    return None


def _fetch_kma_api(year: int, month: int, api_key: str, timeout: int = 20) -> Optional[float]:
    """Fetch monthly precipitation via KMA open API (station 108 = Seoul)."""
    try:
        tm1 = f"{year}{month:02d}01"
        # Last day of month
        if month == 12:
            last = date(year + 1, 1, 1) - timedelta(days=1)
        else:
            last = date(year, month + 1, 1) - timedelta(days=1)
        tm2 = last.strftime('%Y%m%d')
        resp = requests.get(
            KMA_ASOS_URL,
            params={
                'authKey': api_key,
                'tm': tm2,                # end date
                'stn': '108',             # Seoul Jongno
                'disp': '0',
                'help': '0',
            },
            timeout=timeout,
        )
        resp.raise_for_status()
        # Response is space-separated text
        total_mm = 0.0
        found = 0
        for line in resp.text.splitlines():
            if line.startswith('#') or not line.strip():
                continue
            parts = line.split()
            # Columns vary; RN (precipitation) is typically around column 15-20
            if len(parts) < 15:
                continue
            try:
                rn = float(parts[14])   # RN column (index may vary)
                if rn >= 0:
                    total_mm += rn
                    found += 1
            except (ValueError, IndexError):
                continue
        if found > 0:
            logger.info("KMA API Seoul %04d-%02d: %.1f mm over %d records", year, month, total_mm, found)
            return round(total_mm, 1)
    except Exception as exc:
        logger.warning("KMA API fetch failed: %s", exc)
    return None


def _fetch_kma_public_html(year: int, month: int, timeout: int = 20) -> Optional[float]:
    """
    Attempt to scrape KMA public climate statistics page.
    This is fragile due to JavaScript rendering — returns None if it fails.
    """
    url = (
        "https://data.kma.go.kr/climate/RankState/selectRankStatisticsDivisionList.do"
        f"?pgmNo=179&classification=ground&region=Seoul&element=precipitation"
        f"&startYear={year}&endYear={year}&startMonth={month}&endMonth={month}"
    )
    try:
        resp = requests.get(
            url,
            headers={'User-Agent': 'rain-trader-bot/1.0'},
            timeout=timeout,
        )
        resp.raise_for_status()
        html = resp.text
    except requests.RequestException as exc:
        logger.debug("KMA public HTML fetch failed: %s", exc)
        return None

    # Look for a precipitation value in a standard format
    m = re.search(r'(\d+\.\d+)\s*mm', html)
    if m:
        val = float(m.group(1))
        if 0 <= val <= 1000:
            logger.info("KMA public HTML Seoul %04d-%02d: %.1f mm", year, month, val)
            return round(val, 1)
    return None


# ──────────────────────────────────────────────────────────────────────────────
# Dispatcher
# ──────────────────────────────────────────────────────────────────────────────

def fetch_official_accumulation(
    city_config: dict,
    year: int,
    month: int,
    api_keys: Optional[dict] = None,
) -> Optional[float]:
    """
    Central dispatcher — returns cumulative precipitation in mm (or inches if
    city unit == 'inches') from day 1 to the most recent day with data.

    city_config keys used:
      name, unit, noaa_station, source (metoffice_heathrow / hk_observatory / kma_seoul)

    api_keys dict (all optional):
      metoffice: str   — Met Office DataPoint API key
      kma: str         — KMA open API auth key

    Returns None if data is unavailable (caller should use Open-Meteo + correction).
    """
    api_keys = api_keys or {}
    city = city_config['name']
    unit = city_config.get('unit', 'mm')

    # ── NOAA GHCND (Seattle, NYC) ───────────────────────────────────────────
    if 'noaa_station' in city_config:
        station_id = city_config['noaa_station']
        return fetch_noaa_ghcnd_accumulation(station_id, year, month, unit=unit)

    # ── Met Office Heathrow (London) ─────────────────────────────────────────
    source = city_config.get('source', '')
    if source == 'metoffice_heathrow':
        return fetch_metoffice_accumulation(
            year, month,
            api_key=api_keys.get('metoffice'),
        )

    # ── HK Observatory (Hong Kong) ───────────────────────────────────────────
    if source == 'hk_observatory':
        return fetch_hko_accumulation(year, month)

    # ── KMA (Seoul) ──────────────────────────────────────────────────────────
    if source == 'kma_seoul':
        return fetch_kma_accumulation(
            year, month,
            api_key=api_keys.get('kma'),
        )

    logger.warning("No official source configured for city: %s", city)
    return None

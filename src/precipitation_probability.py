#!/usr/bin/env python3
"""
Precipitation probability model for Rain-bot.

Core logic:
    P(bracket [a, b]) = fraction of ensemble members where
        actual_accumulated_mm + ensemble_remaining_mm ∈ [a, b)

Where:
    actual_accumulated_mm  = official gov source (same as resolution oracle)
    ensemble_remaining_mm  = Open-Meteo ensemble forecast × correction_factor

Correction factors account for the systematic Open-Meteo overestimation vs
official station data (derived from 14-month comparison):
    London:  0.63  (OM overestimates by +47%)
    Seattle: 0.77  (OM overestimates by +30%)
    NYC:     0.91  (nearly neutral)
    HK/Seoul: 1.0  (to calibrate)
"""

from __future__ import annotations

import logging
import math
import time
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Tuple

import requests

logger = logging.getLogger(__name__)

# Open-Meteo ensemble endpoint
OPEN_METEO_ENSEMBLE_URL = "https://ensemble-api.open-meteo.com/v1/ensemble"

# Default correction factors (from config.yaml om_correction_factors)
DEFAULT_CORRECTION_FACTORS: Dict[str, float] = {
    'London':    0.63,
    'Seattle':   0.77,
    'NYC':       0.91,
    'Hong Kong': 1.0,
    'Seoul':     1.0,
}

# ──────────────────────────────────────────────────────────────────────────────
# Open-Meteo ensemble forecast for precipitation
# ──────────────────────────────────────────────────────────────────────────────

def get_ensemble_precip_forecast(
    lat: float,
    lon: float,
    start_date: date,
    end_date: date,
    timeout: int = 30,
    max_retries: int = 3,
    cooldown_seconds: int = 120,
) -> Optional[Dict[str, List[float]]]:
    """
    Fetch daily total precipitation forecasts from Open-Meteo ensemble API
    for each member between start_date and end_date (inclusive).

    Returns a dict:
        {
            'member_00': [mm_day1, mm_day2, ...],
            'member_01': [...],
            ...
            'dates': ['2026-03-21', '2026-03-22', ...]
        }

    Returns None on failure (caller should treat as missing data).

    Open-Meteo ensemble uses:
    - ECMWF IFS 51 members (default)
    - GFS (Americas) or ICON (EU/Asia) depending on region
    The API auto-selects the best model set based on lat/lon.
    """
    if start_date > end_date:
        logger.info("No forecast days requested (start=%s > end=%s)", start_date, end_date)
        return {'dates': [], 'members': {}}

    params = {
        'latitude': lat,
        'longitude': lon,
        'start_date': start_date.isoformat(),
        'end_date': end_date.isoformat(),
        'daily': 'precipitation_sum',
        'models': 'ecmwf_ifs025',   # 51 members, global, best available
        'timezone': 'UTC',
    }

    for attempt in range(max_retries):
        try:
            resp = requests.get(OPEN_METEO_ENSEMBLE_URL, params=params, timeout=timeout)
            if resp.status_code == 429:
                logger.warning("Open-Meteo rate limit (429) — waiting %ds", cooldown_seconds)
                time.sleep(cooldown_seconds)
                continue
            resp.raise_for_status()
            data = resp.json()
            break
        except requests.RequestException as exc:
            logger.warning("Open-Meteo ensemble attempt %d failed: %s", attempt + 1, exc)
            if attempt < max_retries - 1:
                time.sleep(5)
            else:
                return None

    daily = data.get('daily', {})
    dates = daily.get('time', [])
    if not dates:
        logger.warning("Open-Meteo ensemble returned no daily data for %s/%s", lat, lon)
        return None

    # Extract all member keys (format: precipitation_sum_member<NN>)
    members: Dict[str, List[float]] = {}
    for key, values in daily.items():
        if key.startswith('precipitation_sum') and key != 'precipitation_sum':
            member_name = key.replace('precipitation_sum_', 'member_')
            # Replace None values with 0.0
            members[member_name] = [float(v) if v is not None else 0.0 for v in values]

    if not members:
        # Single deterministic forecast (no ensemble) — wrap as single member
        vals = daily.get('precipitation_sum', [])
        if vals:
            members['member_00'] = [float(v) if v is not None else 0.0 for v in vals]

    logger.info(
        "Open-Meteo ensemble: %d members, %d forecast days (%s → %s)",
        len(members), len(dates), dates[0] if dates else '?', dates[-1] if dates else '?'
    )
    return {'dates': dates, 'members': members}


# ──────────────────────────────────────────────────────────────────────────────
# Remaining forecast aggregation
# ──────────────────────────────────────────────────────────────────────────────

def get_remaining_ensemble_totals(
    lat: float,
    lon: float,
    city_name: str,
    tomorrow: date,
    end_of_month: date,
    correction_factors: Optional[Dict[str, float]] = None,
    **kwargs,
) -> Tuple[Optional[List[float]], int]:
    """
    Return (list of total remaining precipitation per ensemble member, n_members)
    after applying the city-specific correction factor.

    If tomorrow > end_of_month (month complete or last day), returns ([0.0], 1)
    because there is nothing left to forecast.
    """
    if correction_factors is None:
        correction_factors = DEFAULT_CORRECTION_FACTORS
    correction = correction_factors.get(city_name, 1.0)

    if tomorrow > end_of_month:
        return [0.0], 1

    raw = get_ensemble_precip_forecast(
        lat=lat, lon=lon,
        start_date=tomorrow, end_date=end_of_month,
        **kwargs,
    )
    if raw is None:
        return None, 0

    members = raw.get('members', {})
    if not members:
        logger.warning("No ensemble members returned for %s", city_name)
        return None, 0

    totals = []
    for member_name, daily_vals in members.items():
        raw_total = sum(daily_vals)
        corrected = raw_total * correction
        totals.append(corrected)

    logger.info(
        "%s: %d ensemble members, raw mean=%.1fmm, corrected mean=%.1fmm (×%.2f)",
        city_name, len(totals),
        sum(daily_vals) / len(members) * (end_of_month - tomorrow).days,
        sum(totals) / len(totals),
        correction,
    )
    return totals, len(totals)


# ──────────────────────────────────────────────────────────────────────────────
# Bracket probability calculation
# ──────────────────────────────────────────────────────────────────────────────

def calc_bracket_probs(
    actual_mm: float,
    remaining_totals: List[float],
    brackets: List[Dict],
    unit: str = 'mm',
) -> List[Dict]:
    """
    Compute model probability for each bracket.

    Parameters
    ----------
    actual_mm : float
        Official accumulation to date in mm.
    remaining_totals : list of float
        Corrected ensemble total remaining precipitation in mm, one per member.
    brackets : list of dict
        Each bracket: {'low': float, 'high': float, 'outcome_text': str, 'market_price': float, 'token_id': str}
        low/high are in mm (even if original market uses inches — conversion done upstream).
    unit : str
        'mm' or 'inches' — for logging only.

    Returns
    -------
    list of dict with added fields:
        model_prob: float (0..1)
        edge: float (model_prob - market_price_as_fraction)
        ev: float
        kelly: float
    """
    n = len(remaining_totals)
    if n == 0:
        logger.warning("No ensemble members — cannot compute bracket probs")
        return brackets

    results = []
    for bracket in brackets:
        low = bracket['low']     # mm
        high = bracket['high']   # mm or inf
        market_price = float(bracket.get('market_price', 0.5))  # 0..1 fraction

        count = sum(
            1 for r in remaining_totals
            if low <= (actual_mm + r) < (high if not math.isinf(high) else float('inf'))
        )
        model_prob = count / n

        edge = model_prob - market_price
        # EV = model_prob × (1 - market_price) - (1 - model_prob) × market_price
        # Simplified: EV per dollar = model_prob / market_price - 1
        ev = (model_prob / market_price - 1) if market_price > 0 else 0.0

        # Kelly fraction = edge / (1 - market_price) for binary bet
        kelly = edge / (1.0 - market_price) if (1.0 - market_price) > 0 else 0.0

        result = dict(bracket)
        result.update({
            'model_prob': round(model_prob, 4),
            'market_price_frac': round(market_price, 4),
            'market_price_pct': round(market_price * 100, 2),
            'edge': round(edge, 4),
            'edge_pct': round(edge * 100, 2),
            'ev': round(ev, 4),
            'kelly': round(max(0.0, kelly), 4),
            'n_members': n,
            'actual_accumulated_mm': round(actual_mm, 1),
            'forecast_unit': unit,
        })
        results.append(result)

    return results


# ──────────────────────────────────────────────────────────────────────────────
# Full pipeline for one city/market
# ──────────────────────────────────────────────────────────────────────────────

def analyse_precipitation_market(
    city_config: dict,
    brackets: List[Dict],
    actual_mm: Optional[float],
    year: int,
    month: int,
    today: Optional[date] = None,
    correction_factors: Optional[Dict[str, float]] = None,
    ensemble_kwargs: Optional[dict] = None,
) -> Optional[List[Dict]]:
    """
    Full probability pipeline for a single precipitation market.

    Parameters
    ----------
    city_config : dict from config.yaml cities list
    brackets : list of bracket dicts with market_price (fraction 0..1)
    actual_mm : official accumulation to date in mm (None → skip)
    year, month : int
    today : date (defaults to date.today())
    correction_factors : dict overriding DEFAULT_CORRECTION_FACTORS
    ensemble_kwargs : passed to get_remaining_ensemble_totals

    Returns list of bracket dicts enriched with model_prob, edge, ev, kelly.
    Returns None if essential data is missing.
    """
    if today is None:
        today = date.today()

    if actual_mm is None:
        logger.warning(
            "%s %04d-%02d: actual accumulation unavailable — skipping analysis",
            city_config['name'], year, month,
        )
        return None

    # Days remaining
    # Compute last day of the month
    if month == 12:
        end_of_month = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        end_of_month = date(year, month + 1, 1) - timedelta(days=1)

    tomorrow = today + timedelta(days=1)
    days_remaining = max(0, (end_of_month - today).days)

    logger.info(
        "%s %04d-%02d: actual=%.1fmm, days_remaining=%d",
        city_config['name'], year, month, actual_mm, days_remaining,
    )

    # If month is done, remaining = 0 for all members
    if days_remaining == 0:
        remaining_totals = [0.0]
    else:
        remaining_totals, n_members = get_remaining_ensemble_totals(
            lat=city_config['lat'],
            lon=city_config['lon'],
            city_name=city_config['name'],
            tomorrow=tomorrow,
            end_of_month=end_of_month,
            correction_factors=correction_factors,
            **(ensemble_kwargs or {}),
        )
        if remaining_totals is None:
            logger.warning("%s: ensemble forecast unavailable — skipping", city_config['name'])
            return None

    unit = city_config.get('unit', 'mm')
    results = calc_bracket_probs(actual_mm, remaining_totals, brackets, unit=unit)
    return results


# ──────────────────────────────────────────────────────────────────────────────
# Last day of month helper
# ──────────────────────────────────────────────────────────────────────────────

def last_day_of_month(year: int, month: int) -> date:
    if month == 12:
        return date(year + 1, 1, 1) - timedelta(days=1)
    return date(year, month + 1, 1) - timedelta(days=1)

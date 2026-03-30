#!/usr/bin/env python3
"""
Detects and parses Polymarket precipitation markets.

Precipitation markets have questions like:
  "Precipitation in London in March?"
  "Precipitation in Seattle in April?"

Outcomes are brackets in mm or inches:
  "20-30mm"    → {low: 20,    high: 30,   unit: mm}
  "3-4 inches" → {low: 76.2,  high: 101.6, unit: mm}  (converted)
  "<2 inches"  → {low: 0,     high: 50.8,  unit: mm}
  "75mm+"      → {low: 75,    high: inf,   unit: mm}
"""

from __future__ import annotations

import logging
import math
import re
import time
from datetime import date
from typing import Dict, List, Optional, Tuple

import requests

logger = logging.getLogger(__name__)

GAMMA_API_URL = "https://gamma-api.polymarket.com/markets"
CLOB_API_URL = "https://clob.polymarket.com"

# Canonical city names we track (match config.yaml)
TRACKED_CITIES = {'Seattle', 'NYC', 'New York', 'London', 'Hong Kong', 'Seoul'}

# Map alternative names → canonical
CITY_ALIASES = {
    'New York': 'NYC',
    'New York City': 'NYC',
}

MONTH_NAMES = {
    'january': 1, 'february': 2, 'march': 3, 'april': 4,
    'may': 5, 'june': 6, 'july': 7, 'august': 8,
    'september': 9, 'october': 10, 'november': 11, 'december': 12,
}


# ──────────────────────────────────────────────────────────────────────────────
# Bracket parsing
# ──────────────────────────────────────────────────────────────────────────────

def parse_bracket(outcome_text: str) -> Optional[Dict]:
    """
    Parse a precipitation bracket outcome string.

    Returns dict with keys: low, high (both in mm), raw_text, converted_from_inches.
    Returns None if parsing fails.

    Examples:
        "20-30mm"      → {low: 20.0,    high: 30.0,    converted: False}
        "30-40 mm"     → {low: 30.0,    high: 40.0,    converted: False}
        "3-4 inches"   → {low: 76.2,    high: 101.6,   converted: True}
        "<2 inches"    → {low: 0.0,     high: 50.8,    converted: True}
        "2+ inches"    → {low: 50.8,    high: inf,     converted: True}
        "75mm+"        → {low: 75.0,    high: inf,     converted: False}
        "140-150mm"    → {low: 140.0,   high: 150.0,   converted: False}
        "< 10mm"       → {low: 0.0,     high: 10.0,    converted: False}
    """
    text = outcome_text.strip()
    raw_text = text

    # Detect unit
    if re.search(r'inch|"', text, re.IGNORECASE):
        multiplier = 25.4
        converted = True
    else:
        multiplier = 1.0
        converted = False

    # Remove unit suffixes for numeric parsing
    text_clean = re.sub(r'(mm|inches?|")', '', text, flags=re.IGNORECASE).strip()

    # Pattern: "< N" or "<N"
    m = re.match(r'^<\s*([\d.]+)', text_clean)
    if m:
        high = float(m.group(1)) * multiplier
        return {'low': 0.0, 'high': round(high, 2), 'raw_text': raw_text, 'converted_from_inches': converted}

    # Pattern: "N+" or "N +" (open-ended upper)
    m = re.match(r'^([\d.]+)\s*\+', text_clean)
    if m:
        low = float(m.group(1)) * multiplier
        return {'low': round(low, 2), 'high': math.inf, 'raw_text': raw_text, 'converted_from_inches': converted}

    # Pattern: "N-M" or "N – M"
    m = re.match(r'^([\d.]+)\s*[-–]\s*([\d.]+)', text_clean)
    if m:
        low = float(m.group(1)) * multiplier
        high = float(m.group(2)) * multiplier
        return {'low': round(low, 2), 'high': round(high, 2), 'raw_text': raw_text, 'converted_from_inches': converted}

    logger.debug("Could not parse bracket: %r", outcome_text)
    return None


# ──────────────────────────────────────────────────────────────────────────────
# Market question parsing
# ──────────────────────────────────────────────────────────────────────────────

def parse_precipitation_question(question: str) -> Optional[Dict]:
    """
    Extract city and month from a Polymarket precipitation question.

    Returns dict: {city: str, month: int, year: int} or None.

    Patterns:
        "Precipitation in London in March?"
        "Precipitation in Seattle in April?"
        "Will precipitation in NYC exceed ..."   (future format)
    """
    question_lower = question.lower()

    # Extract month
    month_num = None
    for month_name, num in MONTH_NAMES.items():
        if month_name in question_lower:
            month_num = num
            break
    if month_num is None:
        return None

    # Extract city
    city = None
    # Check city names in original case
    for tracked in TRACKED_CITIES:
        if tracked.lower() in question_lower:
            city = CITY_ALIASES.get(tracked, tracked)
            break

    if city is None:
        return None

    # Infer year: if month is in the past relative to now, assume next year
    today = date.today()
    year = today.year
    if month_num < today.month:
        year += 1

    return {'city': city, 'month': month_num, 'year': year}


# ──────────────────────────────────────────────────────────────────────────────
# Gamma API market detection
# ──────────────────────────────────────────────────────────────────────────────

def fetch_precipitation_markets(
    timeout: int = 20,
    max_pages: int = 5,
) -> List[Dict]:
    """
    Fetch active Polymarket markets that are precipitation markets for tracked cities.

    Returns a list of enriched market dicts with keys:
        condition_id, question, city, month, year, outcomes, token_ids, market_prices
    """
    markets = []
    seen_condition_ids = set()

    for page in range(max_pages):
        try:
            resp = requests.get(
                GAMMA_API_URL,
                params={
                    'active': 'true',
                    'closed': 'false',
                    'limit': 100,
                    'offset': page * 100,
                    'tag': 'weather',
                },
                timeout=timeout,
            )
            resp.raise_for_status()
            data = resp.json()
        except requests.RequestException as exc:
            logger.warning("Gamma API page %d failed: %s", page, exc)
            break

        if not data:
            break

        page_markets = data if isinstance(data, list) else data.get('markets', [])
        if not page_markets:
            break

        for market in page_markets:
            question = market.get('question', '')
            if not question:
                continue

            # Only precipitation markets
            question_lower = question.lower()
            if 'precipitation' not in question_lower and 'rainfall' not in question_lower:
                continue

            parsed = parse_precipitation_question(question)
            if not parsed:
                continue

            condition_id = market.get('conditionId') or market.get('condition_id', '')
            if condition_id in seen_condition_ids:
                continue
            seen_condition_ids.add(condition_id)

            # Parse outcomes (brackets)
            outcomes_raw = market.get('outcomes', [])
            if isinstance(outcomes_raw, str):
                import json as _json
                try:
                    outcomes_raw = _json.loads(outcomes_raw)
                except Exception:
                    outcomes_raw = []

            # Token IDs and prices
            tokens = market.get('tokens', [])
            clob_token_ids = market.get('clobTokenIds', [])
            if isinstance(clob_token_ids, str):
                import json as _json
                try:
                    clob_token_ids = _json.loads(clob_token_ids)
                except Exception:
                    clob_token_ids = []

            # Get prices (outcomePrices)
            prices_raw = market.get('outcomePrices', [])
            if isinstance(prices_raw, str):
                import json as _json
                try:
                    prices_raw = _json.loads(prices_raw)
                except Exception:
                    prices_raw = []

            brackets = []
            for i, outcome_text in enumerate(outcomes_raw):
                if not isinstance(outcome_text, str):
                    continue
                bracket = parse_bracket(outcome_text)
                if bracket is None:
                    continue

                # Market price (0..1 fraction)
                try:
                    market_price = float(prices_raw[i]) if i < len(prices_raw) else 0.5
                except (ValueError, TypeError):
                    market_price = 0.5

                # Token ID
                token_id = clob_token_ids[i] if i < len(clob_token_ids) else None

                bracket.update({
                    'outcome_text': outcome_text,
                    'outcome_index': i,
                    'market_price': market_price,    # fraction 0..1
                    'market_price_pct': round(market_price * 100, 2),
                    'token_id': token_id,
                    'condition_id': condition_id,
                })
                brackets.append(bracket)

            if not brackets:
                logger.debug("No parseable brackets for market: %s", question)
                continue

            enriched = {
                'condition_id': condition_id,
                'question': question,
                'city': parsed['city'],
                'month': parsed['month'],
                'year': parsed['year'],
                'brackets': brackets,
                'volume_usdc': float(market.get('volume', 0) or 0),
                'liquidity_usdc': float(market.get('liquidity', 0) or 0),
                'end_date_iso': market.get('endDate', market.get('end_date_iso', '')),
                'active': market.get('active', True),
                'closed': market.get('closed', False),
            }
            markets.append(enriched)
            logger.info(
                "Found precipitation market: %s %s %04d (%d brackets)",
                parsed['city'], _month_name(parsed['month']), parsed['year'], len(brackets),
            )

        # If fewer than 100 results, we've reached the end
        if len(page_markets) < 100:
            break
        time.sleep(0.3)  # polite rate limiting

    return markets


def _month_name(month: int) -> str:
    names = ['', 'January', 'February', 'March', 'April', 'May', 'June',
             'July', 'August', 'September', 'October', 'November', 'December']
    return names[month] if 1 <= month <= 12 else str(month)


# ──────────────────────────────────────────────────────────────────────────────
# Entry window check
# ──────────────────────────────────────────────────────────────────────────────

def is_in_entry_window(
    today: date,
    month: int,
    year: int,
    day_min: int = 15,
    day_max: int = 25,
) -> Tuple[bool, str]:
    """
    Check if today is within the valid entry window for a given market month.

    Returns (allowed, reason_string).
    """
    if today.year != year or today.month != month:
        return False, f"entry_window_wrong_month (market={year}-{month:02d}, today={today})"

    if today.day < day_min:
        return False, f"entry_window_too_early (day={today.day}, min={day_min})"

    if today.day > day_max:
        return False, f"entry_window_too_late (day={today.day}, max={day_max})"

    return True, "ok"

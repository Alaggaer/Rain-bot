#!/usr/bin/env python3
"""
Oracle resolver for Rain-bot.

Resolves open paper trades and shadow trades once the official precipitation
data is available for the target month.

Resolution logic:
  - Fetch official accumulation for the city/month (same source as Polymarket oracle)
  - For each open trade/shadow with matching city+month: mark won or lost
  - A trade is WON if actual_mm falls within [low_mm, high_mm)

Run conditions:
  - After the end of the target month (day 1+ of following month)
  - Data is usually finalised within 5-7 days after month end
  - Resolver retries daily until data is available (max 15 days past month end)
"""

from __future__ import annotations

import json
import logging
import math
from datetime import date, timedelta
from typing import Dict, List, Optional, Tuple

from app_paths import get_logs_dir
from precipitation_sources import fetch_official_accumulation

logger = logging.getLogger(__name__)

MAX_RETRY_DAYS = 15   # give up resolving after 15 days past month end


# ──────────────────────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────────────────────

def _load(path) -> List[Dict]:
    if not path.exists():
        return []
    try:
        with open(path) as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except (json.JSONDecodeError, OSError):
        return []


def _save(path, records: List[Dict]):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'w') as f:
        json.dump(records, f, indent=2, default=str)


def _bracket_won(actual_mm: float, low_mm: float, high_mm: float) -> bool:
    high = high_mm if not math.isinf(high_mm) else float('inf')
    return low_mm <= actual_mm < high


def _last_day_of_month(year: int, month: int) -> date:
    if month == 12:
        return date(year + 1, 1, 1) - timedelta(days=1)
    return date(year, month + 1, 1) - timedelta(days=1)


def _resolution_available(year: int, month: int, today: date) -> Tuple[bool, str]:
    """
    Check if resolution data should be available.
    Data is available after month end + a few days for official publication.
    """
    last_day = _last_day_of_month(year, month)
    days_past = (today - last_day).days

    if days_past < 0:
        return False, f'month not finished yet (ends {last_day})'
    if days_past > MAX_RETRY_DAYS:
        return False, f'past retry window ({days_past} days > {MAX_RETRY_DAYS})'
    return True, 'ok'


# ──────────────────────────────────────────────────────────────────────────────
# Core resolver
# ──────────────────────────────────────────────────────────────────────────────

def resolve_city_month(
    city_config: Dict,
    year: int,
    month: int,
    today: Optional[date] = None,
) -> Optional[float]:
    """
    Fetch the final official accumulation for a city/month.
    Returns actual_mm or None if data not yet available.
    """
    today = today or date.today()
    available, reason = _resolution_available(year, month, today)
    if not available:
        logger.debug("Resolution not available for %s %04d-%02d: %s", city_config['name'], year, month, reason)
        return None

    actual_mm = fetch_official_accumulation(city_config, year, month)
    if actual_mm is None:
        logger.info(
            "Official data not yet available for %s %04d-%02d (will retry tomorrow)",
            city_config['name'], year, month,
        )
    return actual_mm


def resolve_trades(
    city_configs: List[Dict],
    today: Optional[date] = None,
) -> Dict:
    """
    Resolve all open paper trades and shadow trades where the target month
    has ended and official data is available.

    Returns a summary dict with counts of resolved trades.
    """
    today = today or date.today()
    logs_dir = get_logs_dir()
    trades_path = logs_dir / 'trades.json'
    shadow_path = logs_dir / 'shadow_trades.json'

    city_map = {c['name']: c for c in city_configs}

    trades = _load(trades_path)
    shadows = _load(shadow_path)

    # Collect unique (city, year, month) pairs from open trades+shadows
    pending_keys = set()
    for t in trades + shadows:
        if t.get('status') != 'open':
            continue
        city = t.get('city')
        year = t.get('year')
        month = t.get('month')
        if city and year and month:
            pending_keys.add((city, int(year), int(month)))

    if not pending_keys:
        logger.info("Oracle resolver: no open trades/shadows to resolve")
        return {'resolved_trades': 0, 'resolved_shadows': 0, 'skipped': 0}

    # Fetch official data once per (city, month) pair
    official_data: Dict[Tuple, Optional[float]] = {}
    for city_name, year, month in pending_keys:
        city_config = city_map.get(city_name)
        if city_config is None:
            logger.warning("City config not found for %s — cannot resolve", city_name)
            official_data[(city_name, year, month)] = None
            continue
        actual_mm = resolve_city_month(city_config, year, month, today=today)
        official_data[(city_name, year, month)] = actual_mm
        if actual_mm is not None:
            logger.info(
                "Official resolution: %s %04d-%02d = %.1f mm",
                city_name, year, month, actual_mm,
            )

    # Resolve trades
    trades_resolved = 0
    for t in trades:
        if t.get('status') != 'open':
            continue
        key = (t.get('city'), int(t.get('year', 0)), int(t.get('month', 0)))
        actual_mm = official_data.get(key)
        if actual_mm is None:
            continue

        low = float(t.get('low_mm', 0))
        high = float(t.get('high_mm', float('inf')))
        won = _bracket_won(actual_mm, low, high)
        t['status'] = 'won' if won else 'lost'
        t['resolved_at'] = today.isoformat()
        t['outcome_mm'] = actual_mm

        size = float(t.get('position_size_usdc', 0))
        market_price = float(t.get('market_price_pct', 50)) / 100.0
        if won and market_price > 0:
            shares = size / market_price
            t['pnl_usdc'] = round(shares - size, 4)
        else:
            t['pnl_usdc'] = round(-size, 4)

        logger.info(
            "Trade resolved: %s %s → %s (actual=%.1fmm, P&L=%+.2f USDC)",
            t.get('city'), t.get('outcome_text'), t['status'], actual_mm, t['pnl_usdc'],
        )
        trades_resolved += 1

    # Resolve shadow trades
    shadows_resolved = 0
    for t in shadows:
        if t.get('status') != 'open':
            continue
        key = (t.get('city'), int(t.get('year', 0)), int(t.get('month', 0)))
        actual_mm = official_data.get(key)
        if actual_mm is None:
            continue

        low = float(t.get('low_mm', 0))
        high = float(t.get('high_mm', float('inf')))
        won = _bracket_won(actual_mm, low, high)
        t['status'] = 'won' if won else 'lost'
        t['resolved_at'] = today.isoformat()
        t['outcome_mm'] = actual_mm

        # Shadow P&L = what we would have made on a 1 USDC bet
        market_price = float(t.get('market_price_pct', 50)) / 100.0
        if won and market_price > 0:
            t['shadow_pnl_usdc'] = round(1.0 / market_price - 1.0, 4)
        else:
            t['shadow_pnl_usdc'] = round(-1.0, 4)

        logger.info(
            "Shadow resolved: %s %s → %s (actual=%.1fmm) [%s]",
            t.get('city'), t.get('outcome_text'), t['status'], actual_mm, t.get('policy', ''),
        )
        shadows_resolved += 1

    skipped = sum(
        1 for key in pending_keys
        if official_data.get(key) is None
    )

    # Persist
    if trades_resolved > 0:
        _save(trades_path, trades)
    if shadows_resolved > 0:
        _save(shadow_path, shadows)

    logger.info(
        "Oracle resolver done: %d trades resolved, %d shadows resolved, %d pending",
        trades_resolved, shadows_resolved, skipped,
    )
    return {
        'resolved_trades': trades_resolved,
        'resolved_shadows': shadows_resolved,
        'skipped': skipped,
    }


# ──────────────────────────────────────────────────────────────────────────────
# Calibration summary (after resolution)
# ──────────────────────────────────────────────────────────────────────────────

def calibration_summary(city_name: Optional[str] = None) -> Dict:
    """
    Compute winrate and avg edge for resolved shadow trades, by city.
    Useful for adjusting edge_threshold per city.
    """
    shadow_path = get_logs_dir() / 'shadow_trades.json'
    shadows = _load(shadow_path)

    resolved = [
        t for t in shadows
        if t.get('status') in ('won', 'lost')
        and (city_name is None or t.get('city') == city_name)
    ]

    if not resolved:
        return {'city': city_name, 'resolved': 0, 'message': 'no data yet'}

    by_city: Dict[str, List] = {}
    for t in resolved:
        city = t.get('city', 'unknown')
        by_city.setdefault(city, []).append(t)

    result = {}
    for city, trades in by_city.items():
        won = [t for t in trades if t['status'] == 'won']
        edges = [float(t.get('edge_pct', 0) or 0) for t in trades]
        shadow_pnls = [float(t.get('shadow_pnl_usdc', 0) or 0) for t in trades]

        result[city] = {
            'resolved': len(trades),
            'won': len(won),
            'winrate': round(len(won) / len(trades), 4),
            'avg_edge_pct': round(sum(edges) / len(edges), 2),
            'total_shadow_pnl': round(sum(shadow_pnls), 2),
            'avg_shadow_pnl': round(sum(shadow_pnls) / len(shadow_pnls), 4),
        }

    return result

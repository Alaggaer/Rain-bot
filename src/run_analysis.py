#!/usr/bin/env python3
"""
Main analysis pipeline for Rain-bot.

For each active Polymarket precipitation market:
  1. Check entry window (days 15-25 of month)
  2. Fetch official accumulation (gov source)
  3. Fetch ensemble forecast for remaining days
  4. Calculate bracket probabilities
  5. Risk-check each bracket
  6. Return approved trades + shadow trades
"""

from __future__ import annotations

import json
import logging
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml

# Allow running from project root or src/
sys.path.insert(0, str(Path(__file__).parent))

from app_paths import get_config_path, get_logs_dir, get_overrides_path
from precipitation_markets import (
    fetch_precipitation_markets,
    is_in_entry_window,
    _month_name,
)
from precipitation_probability import analyse_precipitation_market
from precipitation_sources import fetch_official_accumulation
from risk_manager import RiskManager

logger = logging.getLogger(__name__)


def load_config() -> dict:
    path = get_config_path()
    with open(path) as f:
        return yaml.safe_load(f)


def load_overrides() -> dict:
    path = get_overrides_path()
    if path.exists():
        try:
            with open(path) as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def merge_overrides(config: dict, overrides: dict) -> dict:
    """Apply cockpit overrides to config (same pattern as weather-bot)."""
    # Disabled cities
    if overrides.get('disabled_cities'):
        config['cities'] = [
            c for c in config.get('cities', [])
            if c['name'] not in overrides['disabled_cities']
        ]
    # Trading param overrides
    if 'trading' in overrides:
        for key, val in overrides['trading'].items():
            if key not in ('mode', 'capital'):  # blocked
                config.setdefault('trading', {})[key] = val
    return config


def run_analysis(today: Optional[date] = None) -> Dict:
    """
    Full analysis cycle.

    Returns:
        {
            'approved': [...],       # brackets to trade
            'shadow': [...],         # shadow trades (rejected or shadow-only)
            'skipped': [...],        # markets outside entry window (no shadow)
            'timestamp': str,
            'day_of_month': int,
        }
    """
    if today is None:
        today = date.today()

    config = load_config()
    overrides = load_overrides()
    config = merge_overrides(config, overrides)
    trading = config.get('trading', {})

    city_map = {c['name']: c for c in config.get('cities', [])}
    correction_factors = trading.get('om_correction_factors', {})
    entry_day_min = int(trading.get('entry_window_day_min', 15))
    entry_day_max = int(trading.get('entry_window_day_max', 25))

    logger.info("=== Rain-bot analysis cycle, day %d of month ===", today.day)

    # Fetch all active Polymarket precipitation markets
    markets = fetch_precipitation_markets()
    logger.info("Found %d active precipitation markets", len(markets))

    approved = []
    shadow = []
    skipped = []

    # Load current open positions for risk checks
    open_positions = _load_open_positions()
    daily_trades_count = _count_daily_trades(today)
    daily_loss, total_loss = _compute_losses()

    for market in markets:
        city_name = market['city']
        month = market['month']
        year = market['year']

        city_config = city_map.get(city_name)
        if city_config is None:
            logger.debug("City %s not in config — skipping", city_name)
            continue

        # Entry window check (outside window → skip, no shadow)
        in_window, window_reason = is_in_entry_window(
            today, month, year,
            day_min=entry_day_min,
            day_max=entry_day_max,
        )

        # Shadow trades are captured even outside window (for calibration)
        # but only if city is configured and we have data

        # Fetch official accumulation
        actual_mm = fetch_official_accumulation(city_config, year, month)
        if actual_mm is None:
            logger.warning(
                "%s %04d-%02d: no official accumulation data — skipping market",
                city_name, year, month,
            )
            continue

        # Compute bracket probabilities
        brackets = market['brackets']
        results = analyse_precipitation_market(
            city_config=city_config,
            brackets=brackets,
            actual_mm=actual_mm,
            year=year,
            month=month,
            today=today,
            correction_factors=correction_factors,
        )
        if results is None:
            logger.warning("%s %04d-%02d: analysis failed", city_name, year, month)
            continue

        # Risk-check each bracket
        risk_mgr = RiskManager(trading_config=trading, today=today)

        for bracket in results:
            opportunity = {
                **bracket,
                'city': city_name,
                'month': month,
                'year': year,
                'market_name': f"{city_name} {_month_name(month)} {year}",
                'condition_id': market['condition_id'],
            }

            if not in_window:
                # Outside entry window → shadow only
                shadow.append({
                    **opportunity,
                    'shadow_reason': window_reason,
                    'policy': 'entry_window_closed',
                })
                continue

            approved_flag, reason = risk_mgr.check(
                opportunity=opportunity,
                city_config=city_config,
                open_positions=open_positions,
                daily_trades_count=daily_trades_count,
                daily_loss=daily_loss,
                total_loss=total_loss,
            )

            if approved_flag:
                size = risk_mgr.calc_position_size(opportunity)
                opportunity['position_size_usdc'] = size
                approved.append(opportunity)
                daily_trades_count += 1  # optimistic count for subsequent checks
            else:
                shadow.append({
                    **opportunity,
                    'shadow_reason': reason,
                    'policy': _reason_to_policy(reason),
                })

    result = {
        'approved': approved,
        'shadow': shadow,
        'skipped': skipped,
        'timestamp': datetime.now(timezone.utc).isoformat(),
        'day_of_month': today.day,
        'markets_scanned': len(markets),
    }
    logger.info(
        "Analysis complete: %d approved, %d shadow, %d skipped",
        len(approved), len(shadow), len(skipped),
    )
    return result


def _reason_to_policy(reason: str) -> str:
    if 'shadow_only_city' in reason:
        return 'shadow_only_city'
    if 'entry_window' in reason:
        return 'entry_window_closed'
    if 'fill_ratio' in reason:
        return 'low_fill_ratio'
    return 'below_strategy_calibration'


def _load_open_positions() -> List[Dict]:
    """Load currently open (unresolved) paper trades."""
    trades_path = get_logs_dir() / 'trades.json'
    if not trades_path.exists():
        return []
    try:
        with open(trades_path) as f:
            trades = json.load(f)
        return [t for t in trades if t.get('status') == 'open']
    except (json.JSONDecodeError, OSError):
        return []


def _count_daily_trades(today: date) -> int:
    """Count trades opened today."""
    trades_path = get_logs_dir() / 'trades.json'
    if not trades_path.exists():
        return 0
    try:
        with open(trades_path) as f:
            trades = json.load(f)
        today_str = today.isoformat()
        return sum(1 for t in trades if t.get('opened_date', '') == today_str)
    except (json.JSONDecodeError, OSError):
        return 0


def _compute_losses() -> Tuple[float, float]:
    """Return (daily_loss, total_loss) in USDC."""
    # TODO: implement proper loss tracking from trades.json
    return 0.0, 0.0


if __name__ == '__main__':
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s %(levelname)s %(name)s: %(message)s',
    )
    result = run_analysis()
    print(f"\nApproved: {len(result['approved'])}")
    for opp in result['approved']:
        print(
            f"  {opp['city']} {opp.get('market_name','')} "
            f"bracket={opp['raw_text']} "
            f"model={opp['model_prob']:.1%} "
            f"market={opp['market_price_pct']:.1f}% "
            f"edge={opp['edge_pct']:+.1f}%"
        )
    print(f"\nShadow: {len(result['shadow'])}")

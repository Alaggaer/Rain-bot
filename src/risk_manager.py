#!/usr/bin/env python3
"""
Risk management for Rain-bot precipitation trades.

Key differences vs weather-bot:
- Entry window gate: only trade day 15-25 of the target month
- Shadow-only city gate: cities with uncalibrated bias stay in shadow
- Lower max_daily_trades (5 vs 10) — monthly markets have low liquidity
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Dict, List, Optional, Tuple

from polymarket_fees import calc_ev_after_fees

logger = logging.getLogger(__name__)


class RiskManager:
    """
    Evaluates whether a precipitation bracket opportunity passes risk gates.

    Approved opportunities go to execution.
    Rejected opportunities go to shadow trades with the rejection reason.
    """

    def __init__(self, trading_config: dict, today: Optional[date] = None):
        self.config = trading_config
        self.today = today or date.today()

        # Basic thresholds
        self.edge_threshold = float(trading_config.get('edge_threshold', 5.0)) / 100.0
        self.min_adjusted_ev = float(trading_config.get('min_adjusted_ev', 0.02))
        self.min_fill_ratio = float(trading_config.get('min_fill_ratio', 0.7))
        self.max_position_size = float(trading_config.get('max_position_size', 3.0))
        self.min_position_size = float(trading_config.get('min_position_size', 1.0))

        # Entry window
        self.entry_day_min = int(trading_config.get('entry_window_day_min', 15))
        self.entry_day_max = int(trading_config.get('entry_window_day_max', 25))

        # Daily limits
        self.max_daily_trades = int(trading_config.get('max_daily_trades', 5))
        self.max_open_total = int(trading_config.get('max_open_positions_total', 8))
        self.max_open_per_city = int(trading_config.get('max_open_positions_per_city', 2))

        # Loss limits
        capital = float(trading_config.get('capital', 100.0))
        self.max_loss_per_day = capital * float(trading_config.get('max_loss_per_day_pct', 5.0)) / 100.0
        self.max_total_loss = capital * float(trading_config.get('max_total_loss_pct', 20.0)) / 100.0

        # Fee config
        self.fee_config = trading_config.get('fees', {})

    def check(
        self,
        opportunity: Dict,
        city_config: Dict,
        open_positions: List[Dict],
        daily_trades_count: int,
        daily_loss: float,
        total_loss: float,
    ) -> Tuple[bool, str]:
        """
        Run all risk checks on a bracket opportunity.

        Returns (approved: bool, reason: str).
        """
        city = opportunity.get('city', '')
        month = opportunity.get('month', 0)
        year = opportunity.get('year', 0)
        model_prob = float(opportunity.get('model_prob', 0))
        market_price = float(opportunity.get('market_price', 0.5))
        edge = float(opportunity.get('edge', 0))

        # 1. Shadow-only city
        if city_config.get('shadow_only', False):
            return False, 'shadow_only_city'

        # 2. Entry window gate
        if year and month:
            in_window, window_reason = self._check_entry_window(month, year)
            if not in_window:
                return False, window_reason

        # 3. Edge threshold
        if edge < self.edge_threshold:
            return False, f'below_edge_threshold (edge={edge:.1%} < {self.edge_threshold:.1%})'

        # 4. Adjusted EV after fees
        ev = calc_ev_after_fees(model_prob, market_price, fee_config=self.fee_config)
        if ev < self.min_adjusted_ev:
            return False, f'below_min_ev (ev={ev:.3f} < {self.min_adjusted_ev:.3f})'

        # 5. Market price sanity (no whale bets at near-certainty)
        if market_price >= 0.95:
            return False, f'market_price_too_high ({market_price:.2%})'
        if market_price <= 0.01:
            return False, f'market_price_too_low ({market_price:.2%})'

        # 6. Min fill ratio (from broker order book)
        fill_ratio = float(opportunity.get('fill_ratio', 1.0))
        if fill_ratio < self.min_fill_ratio:
            return False, f'low_fill_ratio ({fill_ratio:.2f} < {self.min_fill_ratio:.2f})'

        # 7. Daily trade cap
        if daily_trades_count >= self.max_daily_trades:
            return False, f'max_daily_trades ({daily_trades_count}/{self.max_daily_trades})'

        # 8. Total open position cap
        open_count = len(open_positions)
        if open_count >= self.max_open_total:
            return False, f'max_open_positions ({open_count}/{self.max_open_total})'

        # 9. Per-city position cap
        city_open = sum(1 for p in open_positions if p.get('city') == city)
        if city_open >= self.max_open_per_city:
            return False, f'max_open_per_city ({city_open}/{self.max_open_per_city} for {city})'

        # 10. Daily loss limit
        if daily_loss >= self.max_loss_per_day:
            return False, f'daily_loss_limit ({daily_loss:.2f}/{self.max_loss_per_day:.2f})'

        # 11. Total loss limit
        if total_loss >= self.max_total_loss:
            return False, f'total_loss_limit ({total_loss:.2f}/{self.max_total_loss:.2f})'

        return True, 'approved'

    def _check_entry_window(self, month: int, year: int) -> Tuple[bool, str]:
        """Check if today is in the valid entry window for the given market month."""
        today = self.today

        # Market must be for current month
        if today.year != year or today.month != month:
            return False, (
                f'entry_window_wrong_month (market={year}-{month:02d}, today={today})'
            )

        if today.day < self.entry_day_min:
            return False, (
                f'entry_window_too_early (day={today.day}, min={self.entry_day_min})'
            )

        if today.day > self.entry_day_max:
            return False, (
                f'entry_window_too_late (day={today.day}, max={self.entry_day_max})'
            )

        return True, 'ok'

    def calc_position_size(
        self,
        opportunity: Dict,
        kelly_fraction: float = 0.25,
    ) -> float:
        """
        Calculate position size using fractional Kelly, capped at max_position_size.
        Returns size in USDC.
        """
        capital = float(self.config.get('capital', 100.0))
        kelly = float(opportunity.get('kelly', 0.0))
        kelly_size = kelly * kelly_fraction * capital

        size = min(
            max(kelly_size, self.min_position_size),
            self.max_position_size,
        )
        return round(size, 2)

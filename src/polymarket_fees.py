#!/usr/bin/env python3
"""
Polymarket fee model for Rain-bot.
Identical to weather-bot polymarket_fees.py — kept separate per architecture rule.
"""

from __future__ import annotations
from typing import Optional


def calc_fee(
    market_price: float,
    fee_rate: float = 0.025,
    exponent: float = 0.5,
    maker_rebate: float = 0.25,
) -> float:
    """
    Estimate Polymarket taker fee for a YES token purchase.

    Formula:  fee = fee_rate × price^exponent
    maker_rebate reduces the effective fee by 25% if we post (post_only=True).

    Both market_price and return value are in [0, 1] space (not percent).
    """
    fee = fee_rate * (market_price ** exponent)
    return round(fee, 6)


def calc_ev_after_fees(
    model_prob: float,
    market_price: float,
    fee_config: Optional[dict] = None,
) -> float:
    """
    Expected value per dollar invested after Polymarket fees.

    EV = model_prob × (1 - fee) / market_price_with_fee - 1

    Where:
        market_price_with_fee = market_price + fee
        (we pay more than the quoted price due to taker fee)

    Returns EV as a fraction (e.g., 0.05 = 5% positive EV).
    """
    if fee_config is None:
        fee_config = {}

    fee_rate = float(fee_config.get('fee_rate', 0.025))
    exponent = float(fee_config.get('exponent', 0.5))
    maker_rebate = float(fee_config.get('maker_rebate', 0.25))

    fee = calc_fee(market_price, fee_rate=fee_rate, exponent=exponent)
    # Apply maker rebate if relevant (approximate — taker by default)
    effective_fee = fee * (1.0 - maker_rebate * 0.0)  # taker: no rebate

    cost_per_dollar = market_price + effective_fee
    if cost_per_dollar <= 0:
        return 0.0

    payout = model_prob * 1.0  # wins 1.0 per share
    ev = payout / cost_per_dollar - 1.0
    return round(ev, 6)

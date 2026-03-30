#!/usr/bin/env python3
"""
Execution engine for Rain-bot.
Converts approved bracket opportunities into paper or real orders.
"""

from __future__ import annotations

import logging
from typing import Dict, List, Optional

from broker_polymarket import PolymarketBroker
from trade_tracker import TradeTracker

logger = logging.getLogger(__name__)


class ExecutionEngine:
    def __init__(self, trading_config: dict):
        self.config = trading_config
        self.broker = PolymarketBroker(trading_config=trading_config)
        self.tracker = TradeTracker()

    def execute(self, approved: List[Dict], shadow: List[Dict]) -> Dict:
        """
        Execute approved trades and record shadow trades.

        Returns summary with executed trades and shadow records.
        """
        executed = []
        shadow_records = []

        # Enrich with order book data
        token_ids = [str(opp['token_id']) for opp in approved if opp.get('token_id')]
        if token_ids:
            self.broker.fetch_order_books(token_ids)

        for opp in approved:
            size = float(opp.get('position_size_usdc', self.config.get('max_position_size', 3.0)))
            order = self.broker.submit_order(opp, size_usdc=size)
            trade = self.tracker.record_trade(opp, order)
            executed.append({
                'trade_id': trade['id'],
                'city': opp['city'],
                'market_name': opp.get('market_name'),
                'outcome_text': opp.get('outcome_text'),
                'size_usdc': size,
                'order_status': order['status'],
                'model_prob': opp.get('model_prob'),
                'edge_pct': opp.get('edge_pct'),
            })
            logger.info(
                "Executed: %s %s — model=%.1f%% edge=%+.1f%% size=%.2f USDC [%s]",
                opp['city'], opp.get('outcome_text', ''),
                (opp.get('model_prob', 0) or 0) * 100,
                opp.get('edge_pct', 0) or 0,
                size,
                order['status'],
            )

        for opp in shadow:
            reason = opp.get('shadow_reason', 'unknown')
            policy = opp.get('policy', 'below_strategy_calibration')
            record = self.tracker.record_shadow(opp, reason=reason, policy=policy)
            shadow_records.append({
                'shadow_id': record['id'],
                'city': opp['city'],
                'outcome_text': opp.get('outcome_text'),
                'reason': reason,
            })

        return {
            'executed': executed,
            'shadow_recorded': len(shadow_records),
        }

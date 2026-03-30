#!/usr/bin/env python3
"""
Trade journal for Rain-bot.

Writes and reads trades.json + shadow_trades.json in the logs directory.
Each trade record includes all bracket/market metadata plus execution details.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from app_paths import get_logs_dir

logger = logging.getLogger(__name__)


class TradeTracker:
    def __init__(self):
        self.logs_dir = get_logs_dir()
        self.trades_path = self.logs_dir / 'trades.json'
        self.shadow_path = self.logs_dir / 'shadow_trades.json'

    # ── Internal helpers ────────────────────────────────────────────────────

    def _load(self, path: Path) -> List[Dict]:
        if not path.exists():
            return []
        try:
            with open(path) as f:
                data = json.load(f)
                return data if isinstance(data, list) else []
        except (json.JSONDecodeError, OSError):
            return []

    def _save(self, path: Path, records: List[Dict]):
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, 'w') as f:
            json.dump(records, f, indent=2, default=str)

    # ── Paper trades ────────────────────────────────────────────────────────

    def record_trade(self, opportunity: Dict, order: Dict) -> Dict:
        """Record an approved paper/real trade."""
        trades = self._load(self.trades_path)
        now = datetime.now(timezone.utc)
        record = {
            'id': f"rain_{now.strftime('%Y%m%d%H%M%S')}_{opportunity['city']}_{opportunity.get('outcome_text', '')}",
            'status': 'open',
            'opened_at': now.isoformat(),
            'opened_date': date.today().isoformat(),
            # Market info
            'city': opportunity.get('city'),
            'month': opportunity.get('month'),
            'year': opportunity.get('year'),
            'market_name': opportunity.get('market_name'),
            'condition_id': opportunity.get('condition_id'),
            'token_id': opportunity.get('token_id'),
            # Bracket
            'outcome_text': opportunity.get('outcome_text'),
            'low_mm': opportunity.get('low'),
            'high_mm': opportunity.get('high'),
            # Prices & probabilities
            'market_price_pct': opportunity.get('market_price_pct'),
            'model_prob': opportunity.get('model_prob'),
            'edge_pct': opportunity.get('edge_pct'),
            'ev': opportunity.get('ev'),
            'kelly': opportunity.get('kelly'),
            'n_members': opportunity.get('n_members'),
            'actual_accumulated_mm': opportunity.get('actual_accumulated_mm'),
            # Execution
            'position_size_usdc': opportunity.get('position_size_usdc'),
            'order': order,
        }
        trades.append(record)
        self._save(self.trades_path, trades)
        logger.info("Trade recorded: %s", record['id'])
        return record

    def resolve_trade(self, trade_id: str, outcome_mm: float) -> Optional[Dict]:
        """
        Mark a trade as resolved given the official final precipitation.
        Sets status to 'won' or 'lost'.
        """
        trades = self._load(self.trades_path)
        for t in trades:
            if t['id'] != trade_id:
                continue
            low = float(t.get('low_mm', 0))
            high = float(t.get('high_mm', float('inf')))
            import math
            won = low <= outcome_mm < (high if not math.isinf(high) else float('inf'))
            t['status'] = 'won' if won else 'lost'
            t['resolved_at'] = datetime.now(timezone.utc).isoformat()
            t['outcome_mm'] = outcome_mm
            size = float(t.get('position_size_usdc', 0))
            market_price = float(t.get('market_price_pct', 50)) / 100.0
            if won and market_price > 0:
                shares = size / market_price
                t['pnl_usdc'] = round(shares - size, 4)
            else:
                t['pnl_usdc'] = round(-size, 4)
            self._save(self.trades_path, trades)
            logger.info(
                "Trade %s resolved: %s (%.1f mm), P&L=%.2f USDC",
                trade_id, t['status'], outcome_mm, t['pnl_usdc'],
            )
            return t
        logger.warning("Trade %s not found", trade_id)
        return None

    def get_open_trades(self) -> List[Dict]:
        return [t for t in self._load(self.trades_path) if t.get('status') == 'open']

    def get_all_trades(self) -> List[Dict]:
        return self._load(self.trades_path)

    # ── Shadow trades ───────────────────────────────────────────────────────

    def record_shadow(self, opportunity: Dict, reason: str, policy: str) -> Dict:
        """Record a shadow (rejected) trade for calibration."""
        shadows = self._load(self.shadow_path)
        now = datetime.now(timezone.utc)
        record = {
            'id': f"shadow_{now.strftime('%Y%m%d%H%M%S')}_{opportunity['city']}_{opportunity.get('outcome_text', '')}",
            'status': 'open',
            'opened_at': now.isoformat(),
            'opened_date': date.today().isoformat(),
            'shadow_reason': reason,
            'policy': policy,
            # Market info
            'city': opportunity.get('city'),
            'month': opportunity.get('month'),
            'year': opportunity.get('year'),
            'market_name': opportunity.get('market_name'),
            'condition_id': opportunity.get('condition_id'),
            'token_id': opportunity.get('token_id'),
            # Bracket
            'outcome_text': opportunity.get('outcome_text'),
            'low_mm': opportunity.get('low'),
            'high_mm': opportunity.get('high'),
            # Prices & probabilities
            'market_price_pct': opportunity.get('market_price_pct'),
            'model_prob': opportunity.get('model_prob'),
            'edge_pct': opportunity.get('edge_pct'),
            'ev': opportunity.get('ev'),
            'n_members': opportunity.get('n_members'),
            'actual_accumulated_mm': opportunity.get('actual_accumulated_mm'),
        }
        shadows.append(record)
        self._save(self.shadow_path, shadows)
        return record

    def resolve_shadow(self, shadow_id: str, outcome_mm: float) -> Optional[Dict]:
        """Resolve a shadow trade (for calibration purposes)."""
        shadows = self._load(self.shadow_path)
        for t in shadows:
            if t['id'] != shadow_id:
                continue
            import math
            low = float(t.get('low_mm', 0))
            high = float(t.get('high_mm', float('inf')))
            won = low <= outcome_mm < (high if not math.isinf(high) else float('inf'))
            t['status'] = 'won' if won else 'lost'
            t['resolved_at'] = datetime.now(timezone.utc).isoformat()
            t['outcome_mm'] = outcome_mm
            market_price = float(t.get('market_price_pct', 50)) / 100.0
            t['shadow_pnl_usdc'] = round(
                (1.0 / market_price - 1.0) if (won and market_price > 0) else -1.0, 4
            )
            self._save(self.shadow_path, shadows)
            return t
        return None

    def get_shadow_trades(self) -> List[Dict]:
        return self._load(self.shadow_path)

    # ── P&L summary ─────────────────────────────────────────────────────────

    def get_pnl_summary(self) -> Dict:
        trades = self._load(self.trades_path)
        shadows = self._load(self.shadow_path)

        resolved = [t for t in trades if t.get('status') in ('won', 'lost')]
        won = [t for t in resolved if t['status'] == 'won']
        lost = [t for t in resolved if t['status'] == 'lost']
        open_t = [t for t in trades if t.get('status') == 'open']

        total_pnl = sum(float(t.get('pnl_usdc', 0)) for t in resolved)
        winrate = len(won) / len(resolved) if resolved else 0.0

        shadow_resolved = [t for t in shadows if t.get('status') in ('won', 'lost')]
        shadow_pnl = sum(float(t.get('shadow_pnl_usdc', 0)) for t in shadow_resolved)
        shadow_winrate = sum(1 for t in shadow_resolved if t['status'] == 'won') / len(shadow_resolved) if shadow_resolved else 0.0

        return {
            'paper': {
                'total_pnl_usdc': round(total_pnl, 2),
                'resolved': len(resolved),
                'won': len(won),
                'lost': len(lost),
                'open': len(open_t),
                'winrate': round(winrate, 4),
            },
            'shadow': {
                'total_pnl_usdc': round(shadow_pnl, 2),
                'resolved': len(shadow_resolved),
                'winrate': round(shadow_winrate, 4),
            },
        }

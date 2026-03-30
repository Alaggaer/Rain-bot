#!/usr/bin/env python3
"""
Telegram notifications for Rain-bot.
Uses a SEPARATE Telegram bot token (RAIN_BOT_TELEGRAM_TOKEN).
"""

from __future__ import annotations

import logging
import os
from typing import Dict, List, Optional

try:
    import requests as _requests
except ImportError:
    _requests = None

logger = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org/bot{token}/sendMessage"


class TelegramNotifier:
    def __init__(self):
        self.token = os.getenv('RAIN_BOT_TELEGRAM_TOKEN', '')
        self.chat_id = os.getenv('RAIN_BOT_TELEGRAM_CHAT_ID', '')
        self.enabled = bool(self.token and self.chat_id)

    def _send(self, text: str, parse_mode: str = 'HTML') -> bool:
        if not self.enabled or _requests is None:
            return False
        try:
            resp = _requests.post(
                TELEGRAM_API.format(token=self.token),
                json={
                    'chat_id': self.chat_id,
                    'text': text,
                    'parse_mode': parse_mode,
                    'disable_web_page_preview': True,
                },
                timeout=10,
            )
            resp.raise_for_status()
            return True
        except Exception as exc:
            logger.warning("Telegram send failed: %s", exc)
            return False

    def notify_trade(self, trade: Dict):
        """Send alert for an approved trade."""
        opp = trade
        text = (
            f"🌧 <b>Rain-bot TRADE</b>\n"
            f"📍 {opp.get('city')} — {opp.get('market_name','')}\n"
            f"📊 Bracket: <code>{opp.get('outcome_text','')}</code>\n"
            f"📈 Model: {(opp.get('model_prob',0) or 0)*100:.1f}% | "
            f"Market: {opp.get('market_price_pct',0):.1f}%\n"
            f"⚡ Edge: {opp.get('edge_pct',0):+.1f}% | "
            f"EV: {(opp.get('ev',0) or 0)*100:.1f}%\n"
            f"💵 Size: {opp.get('position_size_usdc',0):.2f} USDC | "
            f"Kelly: {(opp.get('kelly',0) or 0)*100:.1f}%\n"
            f"🌡 Accumulated: {opp.get('actual_accumulated_mm',0):.1f}mm\n"
            f"👥 Ensemble: {opp.get('n_members',0)} members"
        )
        self._send(text)

    def notify_shadow(self, shadow: Dict):
        """Send alert for a notable shadow trade (high edge)."""
        edge = float(shadow.get('edge_pct', 0) or 0)
        if abs(edge) < 10:  # only notify high-edge shadows
            return
        text = (
            f"👻 <b>Rain-bot SHADOW</b>\n"
            f"📍 {shadow.get('city')} — {shadow.get('market_name','')}\n"
            f"📊 Bracket: <code>{shadow.get('outcome_text','')}</code>\n"
            f"⚡ Edge: {edge:+.1f}% (shadow — {shadow.get('shadow_reason','')})"
        )
        self._send(text)

    def daily_summary(self, pnl: Dict, trades_today: int):
        """Send end-of-day summary."""
        paper = pnl.get('paper', {})
        shadow = pnl.get('shadow', {})
        text = (
            f"📅 <b>Rain-bot Daily Summary</b>\n"
            f"💰 P&L: {paper.get('total_pnl_usdc', 0):+.2f} USDC\n"
            f"🏆 Winrate: {paper.get('winrate', 0)*100:.1f}% "
            f"({paper.get('won',0)}W / {paper.get('lost',0)}L)\n"
            f"📂 Open: {paper.get('open',0)} positions\n"
            f"👻 Shadow P&L: {shadow.get('total_pnl_usdc',0):+.2f} USDC "
            f"(WR {shadow.get('winrate',0)*100:.1f}%)\n"
            f"📊 Trades today: {trades_today}"
        )
        self._send(text)

    def error_alert(self, message: str):
        text = f"⚠️ <b>Rain-bot ERROR</b>\n{message}"
        self._send(text)

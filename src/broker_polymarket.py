#!/usr/bin/env python3
"""
Polymarket broker for Rain-bot.
Functionally identical to weather-bot broker_polymarket.py.
Kept separate per architecture rule (no shared files between bots).
"""

from datetime import datetime, timezone
import json
import logging
import os
import time
from pathlib import Path
from typing import Dict, List, Optional

try:
    import requests
except ImportError:
    requests = None

from app_paths import get_logs_dir

try:
    from py_clob_client.client import ClobClient
    from py_clob_client.clob_types import MarketOrderArgs, OrderType
    from py_clob_client.order_builder.constants import BUY
except ImportError:
    ClobClient = None
    MarketOrderArgs = None
    OrderType = None
    BUY = None

logger = logging.getLogger(__name__)


class PolymarketBroker:
    """Prepare simulated orders or submit real orders for Polymarket."""

    def __init__(self, trading_config: Optional[Dict] = None):
        self.trading_config = trading_config or {}
        self.mode = self.trading_config.get('mode', 'paper')
        self.slippage_bps = float(self.trading_config.get('slippage_bps', 50))
        self.price_guard_bps = float(self.trading_config.get('price_guard_bps', 100))
        self.order_tif = self.trading_config.get('order_time_in_force', 'GTC')
        self.post_only = bool(self.trading_config.get('post_only', False))
        self.allow_live_trading = str(os.getenv('POLYMARKET_ALLOW_LIVE_TRADING', 'false')).lower() == 'true'
        self.host = os.getenv('POLYMARKET_HOST', 'https://clob.polymarket.com')
        self.chain_id = int(os.getenv('POLYMARKET_CHAIN_ID', self.trading_config.get('chain_id', 137)))
        self.private_key = os.getenv('POLYMARKET_PRIVATE_KEY', '')
        self.signature_type = int(os.getenv('POLYMARKET_SIGNATURE_TYPE', self.trading_config.get('signature_type', 0)))
        self.funder = os.getenv('POLYMARKET_FUNDER', '')
        self.api_key = os.getenv('POLYMARKET_API_KEY', '')
        self.api_secret = os.getenv('POLYMARKET_API_SECRET', '')
        self.api_passphrase = os.getenv('POLYMARKET_API_PASSPHRASE', '')
        self._client = None
        self._book_cache: Dict[str, Dict] = {}
        self._book_cache_ts: Dict[str, float] = {}
        self._submitted_order_ids: set = self._load_submitted_ids()
        self.book_cache_ttl = float(self.trading_config.get('book_cache_ttl_seconds', 90))

    @staticmethod
    def _submitted_ids_path() -> Path:
        return get_logs_dir() / 'submitted_order_ids.json'

    @classmethod
    def _load_submitted_ids(cls) -> set:
        path = cls._submitted_ids_path()
        if path.exists():
            try:
                with open(path) as f:
                    data = json.load(f)
                    return set(data) if isinstance(data, list) else set()
            except (json.JSONDecodeError, OSError):
                return set()
        return set()

    def _persist_submitted_id(self, order_id: str):
        self._submitted_order_ids.add(order_id)
        path = self._submitted_ids_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, 'w') as f:
            json.dump(list(self._submitted_order_ids), f)

    @staticmethod
    def _price_to_share_price(price_percent: float) -> float:
        return price_percent / 100.0

    def _limit_price(self, opportunity: Dict) -> float:
        market_price = float(opportunity.get('execution_reference_price') or opportunity.get('market_price_pct', 50))
        raw_limit = market_price * (1 + (self.price_guard_bps / 10000))
        return round(min(99.0, max(1.0, raw_limit)), 2)

    @staticmethod
    def _safe_float(value) -> Optional[float]:
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def fetch_order_books(self, token_ids: List[str]) -> Dict[str, Dict]:
        now = time.monotonic()
        pending = [
            token_id for token_id in token_ids
            if token_id and (
                token_id not in self._book_cache
                or (now - self._book_cache_ts.get(token_id, 0)) > self.book_cache_ttl
            )
        ]
        if pending and requests is not None:
            try:
                response = requests.post(
                    f"{self.host}/books",
                    json=[{'token_id': token_id} for token_id in pending[:500]],
                    headers={'Content-Type': 'application/json', 'User-Agent': 'rain-trader-bot/1.0'},
                    timeout=15,
                )
                response.raise_for_status()
                payload = response.json()
                if isinstance(payload, list):
                    for book in payload:
                        asset_id = str(book.get('asset_id') or '')
                        if asset_id:
                            self._book_cache[asset_id] = book
                            self._book_cache_ts[asset_id] = now
            except Exception as exc:
                logger.warning("Unable to fetch order books: %s", exc)
        return {token_id: self._book_cache.get(token_id, {}) for token_id in token_ids if token_id}

    def _estimate_buy_fill(self, asks: List[Dict], size_usdc: float, limit_price_percent: float,
                           wall_threshold: float = 0.98) -> Dict:
        target_notional = max(size_usdc, 0.0)
        limit_price = limit_price_percent / 100.0
        spent = 0.0
        acquired_shares = 0.0
        available_notional = 0.0
        available_shares = 0.0

        normalized_asks = []
        for level in asks:
            price = self._safe_float(level.get('price'))
            size = self._safe_float(level.get('size'))
            if price is None or size is None or price <= 0 or size <= 0:
                continue
            if price >= wall_threshold:
                continue
            normalized_asks.append((price, size))
        normalized_asks.sort(key=lambda item: item[0])

        for price, size in normalized_asks:
            if price > limit_price:
                break
            level_notional = price * size
            available_notional += level_notional
            available_shares += size
            remaining = target_notional - spent
            if remaining <= 0:
                continue
            take_notional = min(level_notional, remaining)
            spent += take_notional
            acquired_shares += take_notional / price

        fill_ratio = round((spent / target_notional), 4) if target_notional > 0 else 0.0
        execution_price = round((spent / acquired_shares) * 100, 2) if acquired_shares > 0 else None
        return {
            'available_notional_at_limit_usdc': round(available_notional, 4),
            'estimated_cost_usdc': round(spent, 4),
            'estimated_fill_shares': round(acquired_shares, 4),
            'fill_ratio': fill_ratio,
            'execution_price': execution_price,
        }

    def summarize_order_book(self, token_id: Optional[str], size_usdc: float, limit_price_percent: float) -> Dict:
        if not token_id:
            return {'book_available': False, 'book_reason': 'missing_token_id'}
        book = self.fetch_order_books([str(token_id)]).get(str(token_id), {})
        if not book:
            return {'book_available': False, 'book_reason': 'book_unavailable', 'token_id': str(token_id)}

        bids = book.get('bids') or []
        asks = book.get('asks') or []
        best_bid = self._safe_float(bids[-1].get('price')) if bids else None
        best_ask = self._safe_float(asks[0].get('price')) if asks else None

        wall_threshold = 0.98
        real_asks = [
            (self._safe_float(a.get('price')), self._safe_float(a.get('size')))
            for a in asks
            if self._safe_float(a.get('price')) is not None
            and self._safe_float(a.get('price')) < wall_threshold
        ]
        real_asks.sort(key=lambda x: x[0])
        effective_best_ask = real_asks[0][0] if real_asks else best_ask

        spread_percent = None
        midpoint = None
        if best_bid is not None and effective_best_ask is not None:
            midpoint = (best_bid + effective_best_ask) / 2
            spread_percent = round((effective_best_ask - best_bid) * 100, 2)

        fill = self._estimate_buy_fill(asks, size_usdc=size_usdc, limit_price_percent=limit_price_percent)
        return {
            'book_available': True,
            'token_id': str(token_id),
            'best_bid': round(best_bid * 100, 2) if best_bid is not None else None,
            'best_ask': round(best_ask * 100, 2) if best_ask is not None else None,
            'effective_best_ask': round(effective_best_ask * 100, 2) if effective_best_ask is not None else None,
            'midpoint_price': round(midpoint * 100, 2) if midpoint is not None else None,
            'book_spread_percent': spread_percent,
            **fill,
        }

    def build_order(self, opportunity: Dict, size_usdc: float) -> Dict:
        timestamp = datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')
        live_blocker = self._live_ready()
        return {
            'mode': self.mode,
            'status': 'paper_created' if self.mode == 'paper' else ('submit_ready' if live_blocker is None else live_blocker),
            'order_id': (
                f"{self.mode}_{timestamp}_{opportunity['city']}_"
                f"{opportunity.get('outcome_text', 'bracket')}"
            ),
            'size_usdc': round(size_usdc, 2),
            'limit_price': self._limit_price(opportunity),
            'submitted': False,
            'submit_ready': live_blocker is None,
            'estimated_shares': round(size_usdc / (float(opportunity.get('market_price_pct', 50)) / 100), 4),
        }

    def _live_ready(self) -> Optional[str]:
        if self.mode != 'real':
            return 'paper_mode'
        if not self.allow_live_trading:
            return 'live_disabled'
        if ClobClient is None:
            return 'missing_py_clob_client'
        if not self.private_key or not self.funder:
            return 'missing_live_credentials'
        return None

    def submit_order(self, opportunity: Dict, size_usdc: float) -> Dict:
        order = self.build_order(opportunity, size_usdc)
        if not order['submit_ready']:
            return order

        order_id = order.get('order_id', '')
        if order_id and order_id in self._submitted_order_ids:
            order['status'] = 'duplicate_blocked'
            order['submit_ready'] = False
            return order

        token_id = opportunity.get('token_id')
        if not token_id:
            order['status'] = 'missing_token_id'
            order['submit_ready'] = False
            return order

        try:
            client = self._get_client()
            market_order_args = MarketOrderArgs(
                token_id=str(token_id),
                amount=round(size_usdc, 2),
                side=BUY,
            )
            signed_order = client.create_market_order(market_order_args)
            tif = OrderType.GTC if self.order_tif.upper() == 'GTC' else OrderType.FOK
            response = client.post_order(signed_order, tif)
            order['status'] = 'submitted'
            order['submitted'] = True
            order['submission_response'] = response
            self._persist_submitted_id(order_id)
            order['submitted_order_id'] = response.get('orderID') or response.get('id') or order_id
            return order
        except Exception as exc:
            logger.error("Polymarket live submission failed: %s", exc)
            order['status'] = 'submission_failed'
            order['submit_ready'] = False
            order['submission_error'] = str(exc)
            return order

    def _get_client(self):
        if self._client is not None:
            return self._client
        self._client = ClobClient(
            host=self.host,
            key=self.private_key,
            chain_id=self.chain_id,
            signature_type=self.signature_type,
            funder=self.funder,
        )
        if self.api_key and self.api_secret and self.api_passphrase:
            self._client.set_api_creds({
                'key': self.api_key,
                'secret': self.api_secret,
                'passphrase': self.api_passphrase,
            })
        else:
            creds = self._client.create_or_derive_api_creds()
            self._client.set_api_creds(creds)
        return self._client

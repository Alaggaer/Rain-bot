#!/usr/bin/env python3
"""
Rain-bot daemon.

Runs once daily (default: 08:00 UTC).
Cycle: fetch markets → analyse → risk check → execute/shadow → notify.
Also resolves previous month's trades once official data is available.

Unlike weather-bot (every 5-30 min), precipitation markets move slowly
enough that a daily scan is sufficient.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

import yaml

# Allow running from project root or src/
sys.path.insert(0, str(Path(__file__).parent))

from app_paths import get_config_path, get_logs_dir
from execution_engine import ExecutionEngine
from oracle_resolver import resolve_trades, calibration_summary
from run_analysis import load_config, load_overrides, merge_overrides, run_analysis
from telegram_notifier import TelegramNotifier
from trade_tracker import TradeTracker

logger = logging.getLogger(__name__)

# ── Signal handling ──────────────────────────────────────────────────────────
_RUNNING = True
_KILL_REQUESTED = False


def _handle_sigterm(signum, frame):
    global _RUNNING
    logger.info("SIGTERM received — stopping after current cycle")
    _RUNNING = False


def _handle_sigusr1(signum, frame):
    global _KILL_REQUESTED
    logger.warning("SIGUSR1 received — kill switch activated")
    _KILL_REQUESTED = True


signal.signal(signal.SIGTERM, _handle_sigterm)
signal.signal(signal.SIGUSR1, _handle_sigusr1)


# ── Kill switch ───────────────────────────────────────────────────────────────

def _is_killed() -> bool:
    """Check both signal and file-based kill switch."""
    if _KILL_REQUESTED:
        return True
    kill_file = get_logs_dir() / 'KILL'
    return kill_file.exists()


# ── Status file ───────────────────────────────────────────────────────────────

def _write_status(status: dict):
    status_path = get_logs_dir() / 'runtime_status.json'
    status_path.parent.mkdir(parents=True, exist_ok=True)
    status['updated_at'] = datetime.now(timezone.utc).isoformat()
    with open(status_path, 'w') as f:
        json.dump(status, f, indent=2, default=str)


# ── Main cycle ────────────────────────────────────────────────────────────────

def run_cycle():
    """Execute one full analysis + execution cycle."""
    today = date.today()
    logger.info("=== Rain-bot cycle start: %s ===", today.isoformat())
    _write_status({'status': 'running', 'cycle_date': today.isoformat()})

    config = load_config()
    overrides = load_overrides()
    config = merge_overrides(config, overrides)
    trading = config.get('trading', {})

    notifier = TelegramNotifier()
    tracker = TradeTracker()
    engine = ExecutionEngine(trading_config=trading)

    try:
        # Analysis
        result = run_analysis(today=today)
        approved = result.get('approved', [])
        shadow = result.get('shadow', [])

        # Execution
        exec_result = engine.execute(approved=approved, shadow=shadow)
        executed = exec_result.get('executed', [])

        # Oracle resolution — resolve previous month's trades/shadows
        city_configs = config.get('cities', [])
        resolution = resolve_trades(city_configs=city_configs, today=today)
        if resolution['resolved_trades'] + resolution['resolved_shadows'] > 0:
            pnl = tracker.get_pnl_summary()
            notifier._send(
                f"✅ <b>Rain-bot résolution</b>\n"
                f"📊 {resolution['resolved_trades']} trades résolus, "
                f"{resolution['resolved_shadows']} shadows résolus\n"
                f"💰 P&L total: {pnl['paper']['total_pnl_usdc']:+.2f} USDC | "
                f"WR {pnl['paper']['winrate']*100:.1f}%"
            )

        # Telegram notifications for executed trades
        for trade in executed:
            notifier.notify_trade(trade)

        # Notify notable shadow trades (high edge)
        for s in shadow:
            notifier.notify_shadow(s)

        _write_status({
            'status': 'idle',
            'cycle_date': today.isoformat(),
            'last_cycle_at': datetime.now(timezone.utc).isoformat(),
            'markets_scanned': result.get('markets_scanned', 0),
            'approved': len(approved),
            'executed': len(executed),
            'shadow': len(shadow),
        })

        logger.info(
            "Cycle complete: %d executed, %d shadow",
            len(executed), len(shadow),
        )
        return True

    except Exception as exc:
        logger.exception("Cycle failed: %s", exc)
        notifier.error_alert(f"Cycle failed: {exc}")
        _write_status({'status': 'error', 'error': str(exc)})
        return False


def maybe_send_daily_summary(notifier: TelegramNotifier, tracker: TradeTracker):
    """Send end-of-day summary at 22:00 UTC."""
    now_utc = datetime.now(timezone.utc)
    if now_utc.hour == 22 and now_utc.minute < 15:
        pnl = tracker.get_pnl_summary()
        trades_today = 0  # TODO: count from tracker
        notifier.daily_summary(pnl, trades_today)


# ── Scheduler ─────────────────────────────────────────────────────────────────

def _seconds_until_next_run(target_hour_utc: int = 8) -> float:
    """Seconds until next HH:00 UTC."""
    now = datetime.now(timezone.utc)
    target = now.replace(hour=target_hour_utc, minute=0, second=0, microsecond=0)
    if now >= target:
        from datetime import timedelta
        target = target.replace(day=target.day + 1) if target.day < 28 else (
            target + timedelta(days=1)
        )
    return (target - now).total_seconds()


def main():
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s %(levelname)s %(name)s: %(message)s',
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(get_logs_dir() / 'rain_trader.log'),
        ],
    )

    config = load_config()
    run_hour_utc = int(config.get('trading', {}).get('run_hour_utc', 8))
    logger.info("Rain-bot daemon starting (daily cycle at %02d:00 UTC)", run_hour_utc)

    notifier = TelegramNotifier()
    tracker = TradeTracker()
    notifier._send("🌧 Rain-bot daemon started")

    # Run immediately once on startup
    if not _is_killed():
        run_cycle()

    while _RUNNING:
        if _is_killed():
            logger.warning("Kill switch active — daemon paused")
            time.sleep(60)
            continue

        wait = _seconds_until_next_run(target_hour_utc=run_hour_utc)
        logger.info("Next cycle in %.0f seconds (%.1f hours)", wait, wait / 3600)

        # Sleep in small increments to allow clean shutdown
        slept = 0
        while slept < wait and _RUNNING and not _is_killed():
            chunk = min(60, wait - slept)
            time.sleep(chunk)
            slept += chunk
            maybe_send_daily_summary(notifier, tracker)

        if _RUNNING and not _is_killed():
            run_cycle()

    logger.info("Rain-bot daemon stopped")
    notifier._send("🛑 Rain-bot daemon stopped")


if __name__ == '__main__':
    main()

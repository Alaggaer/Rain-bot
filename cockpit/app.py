#!/usr/bin/env python3
"""
Rain-bot cockpit web UI — Flask, port 5051.
Separate from weather-bot cockpit (port 5050).
"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import sys
from datetime import date, datetime, timezone
from functools import wraps
from pathlib import Path

import yaml
from flask import Flask, Response, jsonify, redirect, render_template, request, url_for
from flask import send_file

# Allow imports from src/
sys.path.insert(0, str(Path(__file__).parent.parent / 'src'))

from app_paths import get_config_path, get_logs_dir, get_overrides_path
from trade_tracker import TradeTracker

# Optional: load .env
try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).parent.parent / '.env')
except ImportError:
    pass

app = Flask(__name__, template_folder='templates', static_folder='static')
logger = logging.getLogger(__name__)

COCKPIT_USER = os.getenv('COCKPIT_USERNAME', 'admin')
COCKPIT_PASS = os.getenv('COCKPIT_PASSWORD', 'changeme')

BLOCKED_TRADING_KEYS = {'mode', 'capital'}


# ── Auth ─────────────────────────────────────────────────────────────────────

def requires_auth(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        auth = request.authorization
        if not auth or auth.username != COCKPIT_USER or auth.password != COCKPIT_PASS:
            return Response(
                'Authentication required', 401,
                {'WWW-Authenticate': 'Basic realm="Rain-bot Cockpit"'},
            )
        return f(*args, **kwargs)
    return decorated


# ── Helpers ──────────────────────────────────────────────────────────────────

def load_overrides() -> dict:
    path = get_overrides_path()
    if path.exists():
        try:
            with open(path) as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def save_overrides(overrides: dict):
    path = get_overrides_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'w') as f:
        json.dump(overrides, f, indent=2)


def _load_config() -> dict:
    """Load config with overrides applied."""
    with open(get_config_path()) as f:
        config = yaml.safe_load(f)
    overrides = load_overrides()
    if overrides.get('disabled_cities'):
        config['cities'] = [
            c for c in config.get('cities', [])
            if c['name'] not in overrides['disabled_cities']
        ]
    if 'trading' in overrides:
        for key, val in overrides['trading'].items():
            if key not in BLOCKED_TRADING_KEYS:
                config.setdefault('trading', {})[key] = val
    return config


def _read_status() -> dict:
    status_path = get_logs_dir() / 'runtime_status.json'
    if status_path.exists():
        try:
            with open(status_path) as f:
                return json.load(f)
        except Exception:
            pass
    return {'status': 'unknown'}


# ── Pages ─────────────────────────────────────────────────────────────────────

@app.route('/')
@requires_auth
def index():
    return render_template('dashboard.html', title='Dashboard')


@app.route('/trades')
@requires_auth
def trades_page():
    return render_template('trades.html', title='Trades')


@app.route('/cities')
@requires_auth
def cities_page():
    return render_template('cities.html', title='Cities')


@app.route('/config')
@requires_auth
def config_page():
    return render_template('config.html', title='Config')


@app.route('/logs')
@requires_auth
def logs_page():
    return render_template('logs.html', title='Logs')


# ── API: GET ──────────────────────────────────────────────────────────────────

@app.route('/api/status')
@requires_auth
def api_status():
    return jsonify(_read_status())


@app.route('/api/config')
@requires_auth
def api_config():
    config = _load_config()
    overrides = load_overrides()
    return jsonify({'config': config, 'overrides': overrides})


@app.route('/api/trades')
@requires_auth
def api_trades():
    tracker = TradeTracker()
    trades = tracker.get_all_trades()
    # Filter params
    city = request.args.get('city')
    status = request.args.get('status')
    if city:
        trades = [t for t in trades if t.get('city') == city]
    if status:
        trades = [t for t in trades if t.get('status') == status]
    return jsonify(trades)


@app.route('/api/shadow')
@requires_auth
def api_shadow():
    tracker = TradeTracker()
    return jsonify(tracker.get_shadow_trades())


@app.route('/api/pnl')
@requires_auth
def api_pnl():
    tracker = TradeTracker()
    return jsonify(tracker.get_pnl_summary())


@app.route('/api/cities')
@requires_auth
def api_cities():
    config = _load_config()
    overrides = load_overrides()
    disabled = overrides.get('disabled_cities', [])
    cities = []
    for c in config.get('cities', []):
        cities.append({
            **c,
            'enabled': c['name'] not in disabled,
            'shadow_only': c.get('shadow_only', False),
        })
    return jsonify(cities)


@app.route('/api/logs')
@requires_auth
def api_logs():
    log_path = get_logs_dir() / 'rain_trader.log'
    lines = int(request.args.get('lines', 100))
    level_filter = request.args.get('level', '').upper()
    if not log_path.exists():
        return jsonify([])
    try:
        with open(log_path) as f:
            all_lines = f.readlines()
        tail = all_lines[-lines:]
        if level_filter:
            tail = [l for l in tail if level_filter in l]
        return jsonify([l.rstrip() for l in tail])
    except OSError:
        return jsonify([])


@app.route('/api/export/csv')
@requires_auth
def api_export_csv():
    trade_type = request.args.get('type', 'paper')
    tracker = TradeTracker()
    if trade_type == 'shadow':
        records = tracker.get_shadow_trades()
        filename = f"rain_shadow_{date.today().isoformat()}.csv"
    else:
        records = tracker.get_all_trades()
        filename = f"rain_trades_{date.today().isoformat()}.csv"

    if not records:
        return jsonify([])

    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=records[0].keys(), extrasaction='ignore')
    writer.writeheader()
    writer.writerows(records)
    output.seek(0)
    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={'Content-Disposition': f'attachment; filename="{filename}"'},
    )


# ── API: POST ─────────────────────────────────────────────────────────────────

@app.route('/api/cities/toggle', methods=['POST'])
@requires_auth
def api_cities_toggle():
    data = request.get_json()
    city = data.get('city')
    enabled = data.get('enabled', True)
    if not city:
        return jsonify({'error': 'missing city'}), 400
    overrides = load_overrides()
    disabled = set(overrides.get('disabled_cities', []))
    if enabled:
        disabled.discard(city)
    else:
        disabled.add(city)
    overrides['disabled_cities'] = sorted(disabled)
    save_overrides(overrides)
    return jsonify({'ok': True, 'disabled_cities': overrides['disabled_cities']})


@app.route('/api/config/update', methods=['POST'])
@requires_auth
def api_config_update():
    data = request.get_json()
    blocked = [k for k in data if k in BLOCKED_TRADING_KEYS]
    if blocked:
        return jsonify({'error': f'Blocked keys: {blocked}. Change via SSH only.'}), 403
    overrides = load_overrides()
    trading = overrides.get('trading', {})
    trading.update(data)
    overrides['trading'] = trading
    save_overrides(overrides)
    return jsonify({'ok': True, 'trading': trading})


@app.route('/api/killswitch', methods=['POST'])
@requires_auth
def api_killswitch():
    data = request.get_json()
    action = data.get('action', 'status')
    kill_file = get_logs_dir() / 'KILL'
    if action == 'kill':
        kill_file.touch()
        return jsonify({'ok': True, 'status': 'killed'})
    elif action == 'resume':
        kill_file.unlink(missing_ok=True)
        return jsonify({'ok': True, 'status': 'running'})
    else:
        return jsonify({'killed': kill_file.exists()})


# ── Main ──────────────────────────────────────────────────────────────────────

if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    port = int(os.getenv('COCKPIT_PORT', 5051))
    host = os.getenv('COCKPIT_HOST', '0.0.0.0')
    logger.info("Rain-bot cockpit starting on %s:%d", host, port)
    app.run(host=host, port=port, debug=False)

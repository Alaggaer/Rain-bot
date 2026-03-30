"""
Centralised path resolution for Rain-bot.
VPS canonical path : /opt/rain-trader/
Local dev path     : parent of src/ directory
"""
from pathlib import Path
import os

def _project_root() -> Path:
    """Return project root (parent of src/)."""
    return Path(__file__).resolve().parent.parent


def get_logs_dir() -> Path:
    vps_path = Path('/var/lib/rain-trader/logs')
    if vps_path.parent.parent.exists():
        vps_path.mkdir(parents=True, exist_ok=True)
        return vps_path
    local = _project_root() / 'logs'
    local.mkdir(parents=True, exist_ok=True)
    return local


def get_config_path() -> Path:
    return _project_root() / 'config.yaml'


def get_overrides_path() -> Path:
    return _project_root() / 'cockpit' / 'overrides.json'


def get_project_root() -> Path:
    return _project_root()

#!/bin/bash
# Deploy Rain-bot to VPS
# Usage: ./deploy.sh [VPS_IP]
# Default VPS: 103.241.67.72 (same VPS as weather-bot)

set -e

VPS_IP="${1:-103.241.67.72}"
VPS_PATH="/opt/rain-trader"
SSH="ssh root@$VPS_IP"

echo "=== Rain-bot deploy → $VPS_IP:$VPS_PATH ==="

# 1. Create remote directory
$SSH "mkdir -p $VPS_PATH/src $VPS_PATH/cockpit/templates $VPS_PATH/cockpit/static $VPS_PATH/tests $VPS_PATH/logs"

# 2. Sync files (exclude .env, logs, __pycache__)
rsync -avz --exclude='.env' --exclude='logs/' --exclude='__pycache__/' \
  --exclude='*.pyc' --exclude='.git/' \
  ./ root@$VPS_IP:$VPS_PATH/

# 3. Install dependencies
$SSH "cd $VPS_PATH && pip3 install -r requirements.txt -q"

# 4. Install systemd services
$SSH "cp $VPS_PATH/rain-trader.service /etc/systemd/system/ && cp $VPS_PATH/rain-cockpit.service /etc/systemd/system/ && systemctl daemon-reload"

echo ""
echo "=== Deploy complete ==="
echo ""
echo "Next steps on VPS:"
echo "  1. cp $VPS_PATH/.env.example $VPS_PATH/.env"
echo "  2. nano $VPS_PATH/.env  (fill in tokens)"
echo "  3. systemctl enable rain-trader rain-cockpit"
echo "  4. systemctl start rain-trader rain-cockpit"
echo "  5. Cockpit: http://$VPS_IP:5051"
echo ""
echo "Note: ufw allow 5051/tcp  (if not already open)"

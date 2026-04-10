#!/bin/bash
# deploy.sh — Token Risk Scanner v2.1 deployment script
# Run on server: bash deploy.sh
# SAFE: does NOT touch existing nginx server block.
# Only replaces /var/www/token-scanner/ and restarts the service on port 5000 via gunicorn.

set -e

APP_DIR="/var/www/token-scanner"
SERVICE_NAME="tokenanalyze"
VENV="$APP_DIR/venv"

echo "==> Creating app directory..."
mkdir -p "$APP_DIR/templates"

echo "==> Removing old v1 module files..."
rm -f "$APP_DIR/dexdata.py" "$APP_DIR/onchain.py" "$APP_DIR/security.py"

echo "==> Copying app files..."
cp app.py market_data.py solana_analyzer.py base_analyzer.py social.py scorer.py utils.py "$APP_DIR/"
cp templates/index.html "$APP_DIR/templates/"

echo "==> Copying requirements..."
cp requirements.txt "$APP_DIR/"

echo "==> Creating .env if not exists..."
if [ ! -f "$APP_DIR/.env" ]; then
    cat > "$APP_DIR/.env" << 'EOF'
HELIUS_API_KEY=REPLACE_ME
BASESCAN_API_KEY=
RUGCHECK_API_KEY=
PORT=5000
EOF
    echo "    *** Edit $APP_DIR/.env and set HELIUS_API_KEY ***"
fi

echo "==> Setting up Python venv..."
if [ ! -d "$VENV" ]; then
    python3 -m venv "$VENV"
fi
"$VENV/bin/pip" install --quiet --upgrade pip
"$VENV/bin/pip" install --quiet -r "$APP_DIR/requirements.txt"

echo "==> Installing systemd service..."
cp tokenanalyze.service "/etc/systemd/system/${SERVICE_NAME}.service"
systemctl daemon-reload
systemctl enable "$SERVICE_NAME"

echo "==> (Re)starting service..."
systemctl restart "$SERVICE_NAME"
sleep 3

echo "==> Service status:"
systemctl status "$SERVICE_NAME" --no-pager -l

echo "==> Testing local endpoint..."
curl -s http://127.0.0.1:5000/health

echo ""
echo "✅ Token Risk Scanner v2.2 deployed!"
echo "   App files: $APP_DIR"
echo "   Accessible via: http://204.168.146.44/token-risk/"
echo "   Logs: journalctl -u $SERVICE_NAME -f"
echo "   Log file: /var/log/token-scanner.log"
